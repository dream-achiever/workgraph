# SPDX-License-Identifier: Apache-2.0
"""Questions make the learner think, at the concept's own level (ADR-0077 §19).

Real questions from packs on disk are the fixtures: the recall ones a model
wrote and the scenario ones that already worked."""

from __future__ import annotations

import json
from typing import Any

import pytest

from workgraph.agents.study import curriculum, reader
from workgraph.agents.study import generate as gen
from workgraph.agents.study import questions as qs

ROLE = curriculum.Role("be", "Backend", "distributed systems", ())
GO = "Go programming: Hello World, Packages, and Modules"


@pytest.mark.parametrize(
    "text",
    [
        "What are the three mandatory elements of a Go executable file?",
        "What are the main components of an ATM system?",
        "What is consistent hashing?",
        "List the Go build flags.",
        "Define a Go module.",
        "Describe the main components of Kafka.",
        "What do you understand by eventual consistency?",
    ],
)
def test_recall_questions_are_found(text: str) -> None:
    assert qs.is_recall(text)


@pytest.mark.parametrize(
    "text",
    [
        "Why do we use virtual nodes instead of just adding more physical servers?",
        "Explain how you would secure the PIN entry.",
        "What happens if a file in the folder says package utils?",
        "If you add a node with 100 virtual nodes, how many keys move?",
        "Debug: users report uneven latency across nodes. What are the causes?",
    ],
)
def test_reasoning_questions_pass(text: str) -> None:
    assert not qs.is_recall(text)


def test_depth_basics_day_then_model_then_concept_name() -> None:
    assert qs.depth_of("advanced", "Raft", "basics") == "fundamentals"
    assert qs.depth_of(" Core ", "Raft", "curriculum") == "core"
    assert qs.depth_of(None, GO, "course") == "fundamentals"
    assert qs.depth_of("guru", "Design an ATM", "curriculum") == "advanced"
    assert qs.allowed("fundamentals") == ("basic", "intermediate")
    assert qs.allowed("core")[-1] == "senior"


def test_gate_allows_one_recall_and_flags_levels_above_depth() -> None:
    items = [
        {"q": "What is a Go package?", "level": "basic"},
        {"q": "What are the parts of go.mod?", "level": "basic"},
        {"q": "If two files disagree on the package name, what happens?",
         "level": "staff"},
    ]  # fmt: skip
    bad = qs.problems(items, "fundamentals")
    assert set(bad) == {1, 2}
    assert "memorised" in bad[1] and "above this fundamentals" in bad[2]
    assert qs.problems(items[:1], "advanced") == {}


def test_settle_drops_while_three_remain_else_lowers_and_orders() -> None:
    four = [
        {"q": "Why does Go need package main?", "level": "intermediate"},
        {"q": "What is go.mod?", "level": "basic"},
        {"q": "List the go commands.", "level": "basic"},
        {"q": "If main.go has no func main, what happens?", "level": "basic"},
    ]
    out = qs.settle(four, "fundamentals")
    assert [q["q"] for q in out] == [
        "What is go.mod?",
        "If main.go has no func main, what happens?",
        "Why does Go need package main?",
    ]
    three = [
        {"q": "Why X?", "level": "staff"},
        {"q": "Why Y?", "level": "basic"},
        {"q": "Why Z?", "level": "basic"},
    ]
    assert [q["level"] for q in qs.settle(three, "fundamentals")] == [
        "basic",
        "basic",
        "intermediate",
    ]


class Script:
    def __init__(self, *replies: str) -> None:
        self.replies = list(replies)
        self.users: list[str] = []

    def __call__(self, model: str, system: str, user: str, tokens: int) -> str:
        self.users.append(user)
        if not self.replies:
            raise AssertionError(f"unexpected call: {user[:60]}")
        return self.replies.pop(0)


def _outline(depth: Any, items: list[dict[str, str]]) -> str:
    return json.dumps({"title": "Go basics", "depth": depth, "questions": items})


RECALL_DAY = [
    {"q": "What are the three mandatory elements of a Go executable file?",
     "level": "basic"},
    {"q": "List the go build flags.", "level": "basic"},
    {"q": "Why must every file in a folder share one package name?",
     "level": "intermediate"},
    {"q": "A team ships a 50 MiB microservice; which build flags cut its size?",
     "level": "staff"},
]  # fmt: skip


def test_outline_rewrites_failing_questions_once() -> None:
    fixed = {
        "questions": [
            {"q": "You run go build on a folder with no func main. What happens "
             "and why?", "level": "basic"},
            {"q": "You rename an exported func to lower case; which callers break "
             "and why?", "level": "intermediate"},
        ]
    }  # fmt: skip
    chat = Script(_outline("fundamentals", RECALL_DAY), json.dumps(fixed))
    pick = curriculum.Pick(ROLE, GO, "course")
    data = gen.outline(chat, "w", pick, 4)
    assert "fundamentals" in chat.users[0] and "simplest first" in chat.users[0]
    assert "List the go build flags." in chat.users[1]
    assert "50 MiB" in chat.users[1] and "basic|intermediate" in chat.users[1]
    assert data["depth"] == "fundamentals"
    got = [q["q"] for q in data["questions"]]
    assert "List the go build flags." not in got and not any("MiB" in q for q in got)
    assert {q["level"] for q in data["questions"]} <= {"basic", "intermediate"}
    assert sum(qs.is_recall(q) for q in got) <= 1


def test_outline_fixes_questions_without_a_model_when_the_rewrite_fails() -> None:
    chat = Script(_outline(None, RECALL_DAY), "not json", "still not json")
    data = gen.outline(chat, "w", curriculum.Pick(ROLE, GO, "course"), 4)
    got = data["questions"]
    assert len(got) == 3 and got[0]["level"] == "basic"
    assert "List the go build flags." not in [q["q"] for q in got]
    assert {q["level"] for q in got} <= {"basic", "intermediate"}


def test_pdf_question_page_asks_to_think_before_the_answer() -> None:
    pack = {
        "title": "Raft",
        "questions": [
            {"q": "Why does a leader need a majority?", "level": "basic",
             "answer_md": "UNIQUE-ANSWER-TEXT", "check": {"status": "verified"}},
        ],
        "reviews": [
            {"key": "2026-11-19-raft#1", "from_title": "Raft",
             "q": {"q": "What breaks without terms?", "level": "basic",
                   "answer_md": "REVIEW-ANSWER", "check": {"status": "verified"}}},
        ],
    }  # fmt: skip
    out = reader.html(pack, "2026-11-26")
    q_at = out.index("Why does a leader need a majority?")
    think, turn = out.index(reader.THINK_FIRST, q_at), out.index('class="turn"', q_at)
    assert q_at < think < turn < out.index("UNIQUE-ANSWER-TEXT")
    r_at = out.index("What breaks without terms?")
    assert out.index(reader.THINK_FIRST, r_at) < out.index("REVIEW-ANSWER")
    assert ".turn{break-before:page" in out


def test_questions_all_at_one_level_are_asked_to_climb() -> None:
    from workgraph.agents.study import questions as qg

    same = [
        {"q": f"A cache misses {n} times under load; what do you change and why?",
         "level": "intermediate"}
        for n in range(5)
    ]  # fmt: skip
    bad = qg.problems(same, "fundamentals")
    assert list(bad) == [0] and "make this one basic" in bad[0]
    up = qg.problems([dict(q, level="basic") for q in same], "core")
    assert list(up) == [4] and "intermediate" in up[4]
    # without a model nothing is deleted or relabelled for the ladder alone
    assert len(qg.settle(same, "fundamentals")) == 5
    mixed = [dict(same[0], level="basic"), *same[1:]]
    assert qg.problems(mixed, "fundamentals") == {}


# the five questions of the 2026-12-10 pack (a fundamentals day): all came
# out intermediate and the pack gate failed "ladder: {'intermediate'}"
DAY_12_10 = [
    {"q": "You have a 128K-token model and need 8K tokens of retrieved context "
     "plus a 4K answer; how much history fits and why?", "level": "intermediate"},
    {"q": "A retrieval system returns 10 chunks of 500 tokens, the last turn is "
     "200 tokens; what is left for the answer?", "level": "intermediate"},
    {"q": "A 64K-token model writes incoherent text after 30K tokens; what simple "
     "change would you try first and why?", "level": "intermediate"},
    {"q": "Your chatbot gets many follow-up questions; how would you decide what "
     "stays in the context window?", "level": "intermediate"},
    {"q": "A 1M-token model is slow on video transcripts; why might you still "
     "split the transcript?", "level": "intermediate"},
]  # fmt: skip
BASIC_Q = {
    "q": "You paste 'unbelievable' into a tokenizer and get 3 tokens; why does "
    "the model see pieces instead of one word?",
    "level": "basic",
}


def _climb_day(*rewrites: str) -> tuple[list[dict[str, Any]], Script]:
    # the one rewrite gives the first question back at intermediate
    same = json.dumps({"questions": [DAY_12_10[0]]})
    chat = Script(_outline("fundamentals", DAY_12_10), same, *rewrites)
    pick = curriculum.Pick(ROLE, "Tokenization and context windows", "course")
    return gen.outline(chat, "w", pick, 5)["questions"], chat


def test_a_day_left_at_one_level_asks_the_writer_for_a_real_basic_question() -> None:
    got, chat = _climb_day(json.dumps({"questions": [BASIC_Q]}))
    assert "make this one basic" in chat.users[1]  # the rewrite, as before
    assert len(chat.users) == 3 and "make this one basic" in chat.users[2]
    assert got[0] == {**got[0], "q": BASIC_Q["q"], "level": "basic"}
    assert [q["level"] for q in got] == ["basic"] + ["intermediate"] * 4


def test_a_recall_or_same_level_reply_is_not_taken_and_nothing_is_relabelled() -> None:
    recall = {"questions": [{"q": "What is a token?", "level": "basic"}]}
    got, _ = _climb_day(json.dumps(recall))
    assert {q["level"] for q in got} == {"intermediate"}
    assert "What is a token?" not in [q["q"] for q in got]
    same = {"questions": [dict(BASIC_Q, level="intermediate")]}
    got, _ = _climb_day(json.dumps(same))
    assert BASIC_Q["q"] not in [q["q"] for q in got]
    got, _ = _climb_day("not json", "still not json")  # the model fails: as before
    assert {q["level"] for q in got} == {"intermediate"} and len(got) == 5
