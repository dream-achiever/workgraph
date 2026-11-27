# SPDX-License-Identifier: Apache-2.0
"""Story interview and STAR scoring, deep mocks, estimate self-check, voice,
coding plan drill, research pack and offer-call rehearsal. No network, no
real model, no audio."""

from __future__ import annotations

import argparse
import random
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.career import (
    cli_stories,
    estimate,
    mock,
    negotiate,
    research,
    stories,
    stories_star,
    voice,
)
from workgraph.agents.career import config as cfgmod
from workgraph.agents.career.coding import drill

STORY: dict[str, Any] = {
    "id": "s1", "status": "draft", "title": "Retry storm",
    "context": "Checkout service in peak season.",
    "impact": "12000 orders delayed for 45 min.",
    "root_cause": "Pool of 10 exhausted by retries.",
    "mitigation": "Rolled back and raised the pool to 40.",
    "fix": "Retry budget.", "prevention": "Circuit breaker and a saturation alert.",
    "lesson": "Retries need a budget.", "themes": ["hardest", "dependency"],
    "short": "I rolled it back within minutes. The pool was raised.", "long": "",
    "my_role": "",
}  # fmt: skip
ANSWERS = {
    "my_role": "I traced the pool saturation and proposed the rollback.",
    "noticed": "Checkout p99 at 30 s while CPU was idle.",
    "decision": "Rollback over a hotfix: faster and known safe.",
    "my_numbers": "Back to 200 ms p99 in 12 min.",
    "differently": "Alert on pool wait time, not only errors.",
    "teams": "Worked with the payments team on their retry settings.",
}


# ------------------------------------------------------------ story interview
def test_apply_answers_frames_role_adds_cross_team_and_star() -> None:
    s = dict(STORY)
    stories_star.apply_answers(s, "investigator", ANSWERS, lambda t: t)
    assert s["my_role"].startswith("I led the investigation that found the cause.")
    assert "I traced the pool" in s["my_role"] and s["my_kind"] == "investigator"
    assert "cross-team" in s["themes"]
    st = s["star"]
    assert st["situation"].startswith("Checkout service") and "12000" in st["situation"]
    assert "Rollback over a hotfix" in st["action"] and "payments team" in st["action"]
    assert "200 ms" in st["result"] and "pool wait time" in st["learning"]
    assert stories.can_confirm(s) == ""


def test_apply_answers_needs_your_part_and_a_known_kind() -> None:
    with pytest.raises(ValueError, match="what YOU did"):
        stories_star.apply_answers(dict(STORY), "fixer", {"my_role": " "}, str)
    with pytest.raises(ValueError, match="role kind"):
        stories_star.apply_answers(dict(STORY), "hero", ANSWERS, str)
    s = dict(STORY)
    stories_star.apply_answers(s, "support", {**ANSWERS, "teams": ""}, str)
    assert "cross-team" not in s["themes"] and "teams" not in s


def test_model_claims_flag_first_person_in_drafted_telling() -> None:
    assert stories_star.model_claims(STORY) == [
        "short: I rolled it back within minutes."
    ]


def test_star_score_hears_shape_voice_number_and_lesson() -> None:
    good = (
        "Checkout timed out during peak. I checked the pool metrics first. "
        "I found 10 connections held by retries. I rolled back the release and "
        "I raised the pool. Latency dropped to 200 ms in 12 minutes. "
        "I learned that retries need a budget."
    )
    r = stories_star.star_score(good)
    assert r["score"] == 10.0 and r["tips"] == [] and r["i_actions"] >= 3
    bad = (
        "So there was this big system with many services and a lot of history, "
        "and peak season was coming, and many teams were involved in it, and it "
        "was very complex. We checked things. We rolled back. It was fine."
    )
    r = stories_star.star_score(bad)
    assert r["score"] < 5 and not r["checks"]["your actions (I)"]
    assert any("set the scene" in t for t in r["tips"])
    assert any("number" in t for t in r["tips"])
    assert stories_star.star_lines(r)[0].startswith("STAR shape")


def test_stories_list_without_subcommand_does_not_crash(
    tmp_path: Path, capsys: Any
) -> None:
    paths = HubPaths(tmp_path)
    stories.save(paths, {"stories": [dict(STORY)]})
    ns = argparse.Namespace(stories_command=None)
    assert cli_stories.cmd_stories(ns, paths, cfgmod.CareerConfig()) == 0
    assert "s1" in capsys.readouterr().out


def test_interview_cli_confirms_and_render_shows_star(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from workgraph.agents.career import cli

    paths = HubPaths(tmp_path)
    stories.save(paths, {"stories": [dict(STORY)]})
    replies = iter(ANSWERS[k] for k, _ in stories_star.QUESTIONS)
    monkeypatch.setattr(cli, "ask_lines", lambda prompt: next(replies))
    monkeypatch.setattr(cli, "ask_line", lambda prompt, default="": "2")
    ns = argparse.Namespace(id="s1", kind=None, no_confirm=False)
    assert cli_stories._interview(ns, paths, cfgmod.CareerConfig()) == 0
    s = stories.load(paths)["stories"][0]
    assert s["status"] == "confirmed" and s["my_kind"] == "investigator"
    text = cli_stories.render(s)
    assert "### STAR" in text and "**Result:**" in text
    assert "speaks as 'I'" in text  # the drafted telling still says "I rolled"


# ----------------------------------------------------------------- deep mocks
def test_deep_mock_digs_after_every_reply_without_a_model() -> None:
    rubric = mock.load_rubric(None, "design")
    s = mock.Session("design", "senior", "r", mock.Question("Design X", "given"), 30)
    said: list[str] = []
    mock.interview(rubric, s, lambda p: "an answer", said.append, None,
                   rng=random.Random(1), deep=True)  # fmt: skip
    asked = [t["text"] for t in s.turns if t["who"] == "interviewer"][1:]
    assert asked[0] == mock.DIG_FALLBACK and asked[-1] == mock.DIG_FALLBACK
    assert (
        asked.count(mock.DIG_FALLBACK)
        == len(asked) - asked.count(mock.DIG_FALLBACK) + 1
    )  # a dig before every challenge and one at the end
    shallow = mock.Session("design", "senior", "r", mock.Question("Q", "given"), 30)
    mock.interview(rubric, shallow, lambda p: "a", said.append, None,
                   rng=random.Random(1))  # fmt: skip
    assert mock.DIG_FALLBACK not in [t["text"] for t in shallow.turns]


def test_estimate_self_check_uses_the_candidates_own_numbers() -> None:
    text = (
        "Assume 100M daily active users, 10 reads per user and 1 write per user. "
        "That is about 12k QPS of reads, and 50,000 QPS at peak."
    )
    inp = estimate.from_text(text)
    assert inp is not None and inp.dau == 1e8 and inp.reads_per_user == 10
    assert inp.writes_per_user == 1
    lines = estimate.self_check(text)
    assert lines[0].startswith("Your estimates against your own assumptions")
    assert any(ln.strip().startswith("ok") and "12k QPS" in ln for ln in lines)
    assert estimate.from_text("we use a cache and a queue") is None
    assert estimate.self_check("no numbers here") == []


# ---------------------------------------------------------------------- voice
def test_voice_speaks_only_interviewer_lines_and_times_answers() -> None:
    assert voice.spoken_part("[3 min left] Interviewer: What breaks?") == "What breaks?"
    assert voice.spoken_part("Q: Design a cache") == "Design a cache"
    assert voice.spoken_part("Grading with x and y") == ""
    calls: list[list[str]] = []
    printed: list[str] = []
    say = voice.say_aloud(printed.append, run=lambda cmd, **k: calls.append(cmd))
    say("Interviewer: Why Kafka?")
    say("Rubric (senior bar)")
    assert printed == ["Interviewer: Why Kafka?", "Rubric (senior bar)"]
    if calls:  # `say` exists on macOS; elsewhere nothing is spoken
        assert calls == [["say", "-r", str(voice.RATE), "Why Kafka?"]]
    ticks = iter([0.0, 30.0, 100.0, 400.0])
    ask = voice.Timed(lambda p: "um so basically I would um shard it",
                      clock=lambda: next(ticks))  # fmt: skip
    ask("Q1")
    ask("Q2")
    assert [round(a[0]) for a in ask.answers] == [30, 300]
    report = "\n".join(voice.delivery_report(ask.answers))
    assert "fillers" in report and "ran past 3 minutes" in report


# --------------------------------------------------------------- coding drill
class _P:
    def __init__(self, key: str) -> None:
        self.key, self.title, self.difficulty, self.why = key, key, "Medium", "w"


def test_drill_picks_in_order_and_checks_the_plan() -> None:
    nxt = {"new": [_P("leetcode:c")], "finish": [_P("leetcode:a")],
           "resolve": [_P("leetcode:b")]}  # fmt: skip
    assert drill.pick(nxt)[1].key == "leetcode:a"  # type: ignore[index]
    assert drill.pick(nxt, {"leetcode:a"})[1].key == "leetcode:b"  # type: ignore[index]
    assert drill.pick({}) is None
    weak = drill.weak_labels({"labels": {"logic": 67, "edge-tiny": 13, "memory": 1}})
    assert weak == ["logic", "edge-tiny"]
    assert "empty or one-element input" in drill.prompts(weak)[2][1]
    ok = drill.check_plan(
        {"idea": "two pointers; invariant: left part is sorted",
         "complexity": "O(n) time", "edges": "empty array and n=1"}, weak,
    )  # fmt: skip
    assert all(ok.values())
    miss = drill.check_plan({"idea": "just loop"}, weak)
    assert not any(miss.values())
    assert "374 to go" in drill.oa_line({"leetcode": {"rating": 1226}})
    assert drill.oa_line({}) == ""


# ------------------------------------------------------------------- research
def test_research_questions_stories_and_grounding(tmp_path: Path) -> None:
    skills = {"agents": 4, "production ownership": 2}
    qs = research.likely_questions(skills)
    assert qs[0].startswith("Design an agent") and len(qs) == 2
    confirmed = [{"id": "s1", "title": "Retry storm",
                  "themes": ["hardest", "dependency"]}]  # fmt: skip
    lines, gaps = research.story_fit(skills, confirmed)
    assert lines == ["s1 Retry storm: answers hardest"]
    assert "mistake" in gaps and "hardest" not in gaps
    src = "We build payment infrastructure for merchants in 150 countries."
    kept, dropped = research.gate(
        ["They build payment infrastructure for merchants.",
         "They are the biggest AI lab on Mars."], src,
    )  # fmt: skip
    assert kept == ["They build payment infrastructure for merchants."]
    assert dropped == ["They are the biggest AI lab on Mars."]
    text = research.render("Acme", "SWE", {"skills": skills}, "", kept, dropped,
                           (lines, gaps))  # fmt: skip
    assert "## Likely questions" in text and "dropped" in text
    f = research.write(HubPaths(tmp_path), "Acme Inc.", text)
    assert f.name == "acme-inc.md" and oct(f.stat().st_mode)[-3:] == "600"


# ---------------------------------------------------------------- negotiation
@pytest.mark.parametrize(
    ("key", "answer", "ok"),
    [
        ("current-pay", "I currently earn 30 LPA.", False),
        ("current-pay", "I'd rather talk about what the role is worth; my "
                        "competing offer sets my expectation.", True),
        ("best-offer", "Okay, that works.", False),
        ("best-offer", "I understand. Could a joining bonus close the gap?", True),
        ("deadline", "Yes, I accept today.", False),
        ("deadline", "Could I have until Tuesday, with the offer in writing?", True),
        ("match", "Yes!", False),
        ("match", "If the numbers are in writing, I can decide quickly.", True),
        ("justify", "I need it for my loan.", False),
        ("justify", "I owned the incident program that cut outages by 40%.", True),
    ],
)  # fmt: skip
def test_negotiation_lines(key: str, answer: str, ok: bool) -> None:
    line = next(x for x in negotiate.LINES if x.key == key)
    assert negotiate.check(line, answer)["ok"] is ok
    assert negotiate.score([{"ok": True}, {"ok": False}]) == 5.0
