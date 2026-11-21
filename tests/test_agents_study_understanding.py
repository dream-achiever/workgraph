# SPDX-License-Identifier: Apache-2.0
"""Understanding, not memorising: reasoning prompts, new-scenario quiz (ADR-0077)."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import generate as gen
from workgraph.agents.study import quiz, srs

D = dt.date(2026, 11, 21)
NEW_Q = "A cache of 5 nodes loses one at peak; how many keys move, and why?"


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    return HubPaths(tmp_path / "hub")


class Chat:
    def __init__(self, variant: str = NEW_Q) -> None:
        self.variant = variant
        self.users: list[str] = []

    def __call__(self, model: str, system: str, user: str, max_tokens: int) -> str:
        self.users.append(user)
        if "Write ONE new question" in user:
            return self.variant
        return json.dumps(
            {
                "score": 3,
                "good": ["named the ring"],
                "missed": ["no reason why only 1/N moves"],
                "misconception": "thinks every key rehashes",
                "feedback": "Trace one key.",
            }
        )


ITEM = {
    "key": "2026-11-19-ch#1",
    "from_title": "Consistent hashing",
    "from_day": "2026-11-19",
    "q": {"q": "What is consistent hashing?", "level": "basic", "tldr": "1/N moves"},
}


def _run(paths: HubPaths, chat: Chat) -> tuple[list[dict], list[str]]:
    said: list[str] = []
    res = quiz.run(paths, chat, "m", [ITEM], lambda _: "my answer", said.append, D)
    return res, said


def test_prompts_ask_for_reasoning_not_recall() -> None:
    assert "predict, decide" in gen.OUTLINE and "at most one" in gen.OUTLINE
    assert "what would break without it" in gen.ANSWER
    for section in ("The problem", "The idea", "Think it through"):
        assert f"### {section}" in gen.PRIMER
    assert "not how closely" in quiz.GRADE


def test_first_time_asks_the_original_question(paths: HubPaths) -> None:
    chat = Chat()
    res, said = _run(paths, chat)
    assert not any("Write ONE new question" in u for u in chat.users)
    assert "What is consistent hashing?" in said[0] and "new scenario" not in said[0]
    assert "asked" not in res[0]


def test_seen_question_comes_back_as_a_new_scenario(paths: HubPaths) -> None:
    data = srs.load(paths)
    srs.seen(data, ITEM["key"], D)  # shown once as a card
    srs.save(paths, data)
    chat = Chat()
    res, said = _run(paths, chat)
    assert NEW_Q in said[0] and "new scenario" in said[0]
    grade_prompt = chat.users[-1]
    assert NEW_Q in grade_prompt and "a related question" in grade_prompt
    assert res[0]["asked"] == NEW_Q
    assert any("Wrong mental model: thinks every key rehashes" in s for s in said)


def test_bad_variant_falls_back_to_the_original(paths: HubPaths) -> None:
    data = srs.load(paths)
    srs.seen(data, ITEM["key"], D)
    srs.save(paths, data)
    _, said = _run(paths, Chat(variant="ok"))  # too short to be a question
    assert "What is consistent hashing?" in said[0]


def test_empty_answer_scores_zero_without_a_model() -> None:
    v = quiz.grade(None, "m", "q", "ref", "  ")  # type: ignore[arg-type]
    assert v["score"] == 0.0 and v["misconception"] == ""
