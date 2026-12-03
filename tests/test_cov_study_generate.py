# SPDX-License-Identifier: Apache-2.0
"""Pack writing with local models: edge cases of parse, review, revise, notes
review (ADR-0077). Every model is a scripted fake."""

from __future__ import annotations

import json
from typing import Any

import pytest

from workgraph.agents.study import curriculum
from workgraph.agents.study import generate as gen

ROLE = curriculum.Role("be", "Backend", "distributed systems", ("Raft",))
LLD = curriculum.Role("lld", "LLD", "Class diagrams and Java", ("Parking lot",))
PICK = curriculum.Pick(ROLE, "Raft", "curriculum")
LONG = "A revised answer that is clearly long enough to keep. " * 6


class Script:
    """Replies in order; records (model, user) of every call."""

    def __init__(self, *replies: str) -> None:
        self.replies = list(replies)
        self.calls: list[tuple[str, str, int]] = []

    def __call__(self, model: str, system: str, user: str, max_tokens: int) -> str:
        self.calls.append((model, user, max_tokens))
        if not self.replies:
            raise AssertionError(f"unexpected call: {user[:60]}")
        return self.replies.pop(0)


def _logs() -> tuple[list[str], Any]:
    out: list[str] = []
    return out, out.append


# ------------------------------------------------------------------ parsing
def test_parse_json_refuses_non_objects() -> None:
    with pytest.raises(ValueError, match="no JSON object"):
        gen.parse_json("[1, 2]")
    # a JSON object must be found; a bare string inside braces is rejected by
    # the decoder itself
    with pytest.raises(ValueError):
        gen.parse_json("{not json}")


def test_split_answer_drops_a_broken_diagram_block() -> None:
    text = "Answer body.\n```diagram\n{bad json,}\n```\nTail."
    body, spec = gen.split_answer(text)
    assert spec is None
    assert "```diagram" not in body and body.startswith("Answer body.")
    assert body.endswith("Tail.")


def test_json_call_retries_once_then_fails() -> None:
    chat = Script("not json", '{"a": 1}')
    assert gen._json_call(chat, "m", "s", "u", 10) == {"a": 1}
    assert "not valid JSON" in chat.calls[1][1]
    with pytest.raises(ValueError):
        gen._json_call(Script("nope", "still nope"), "m", "s", "u", 10)


# ------------------------------------------------------------------ propose
def test_propose_asks_with_past_concepts_and_takes_first_line() -> None:
    chat = Script("  Leader election\nbecause it is common\n")
    name = gen.propose(chat, "w")(ROLE, ["Raft", "Paxos"])
    assert name == "Leader election"
    model, user, tokens = chat.calls[0]
    assert model == "w" and tokens == 60
    assert "- Raft\n- Paxos" in user and "Backend interviews" in user


def test_propose_with_no_past_and_empty_reply() -> None:
    chat = Script("   ")
    assert gen.propose(chat, "w")(ROLE, []) == ""
    assert "- (none)" in chat.calls[0][1]


# ------------------------------------------------------------------ outline
def test_outline_needs_three_questions() -> None:
    reply = json.dumps({"questions": [{"q": "one"}, {"q": " "}, "bad", {"q": "two"}]})
    with pytest.raises(ValueError, match="has 2 questions"):
        gen.outline(Script(reply), "w", PICK, 5)


def test_outline_normalises_levels_trims_and_defaults_title() -> None:
    qs = [{"q": f"q{i}", "level": lvl} for i, lvl in
          enumerate(["basic", "guru", "staff", "senior"])]  # fmt: skip
    data = gen.outline(Script(json.dumps({"questions": qs})), "w", PICK, 3)
    assert [q["level"] for q in data["questions"]] == ["basic", "intermediate", "staff"]
    assert data["title"] == "Raft"


# ------------------------------------------------------------------ review
def test_review_skipped_on_bad_json_logs() -> None:
    logs, log = _logs()
    assert gen._review(Script("x", "y"), "r", "q", "body", log) is None
    assert logs and logs[0].startswith("  review skipped:")


def test_confirm_skips_bad_verdicts_and_handles_no_reply() -> None:
    logs, log = _logs()
    reply = json.dumps(
        {"verdicts": ["junk", {"n": "two", "valid": True}, {"n": None},
                      {"n": 1, "valid": True}, {"n": 9, "valid": True},
                      {"n": 2, "valid": "yes"}]}
    )  # fmt: skip
    judged = gen.confirm(Script(reply), "j", "q", "b", ["a", "b"], log)
    assert judged == (["a"], ["b"])
    assert gen.confirm(Script("no", "no"), "j", "q", "b", ["a"], log) is None
    assert "claim check skipped" in logs[-1]
    assert gen.confirm(Script(), "j", "q", "b", [], log) == ([], [])


def test_check_answer_without_reviewer_is_unchecked() -> None:
    out = gen.check_answer(Script(), "w", "", "sys", "q", "answer", lambda m: None)
    assert out["check"]["status"] == "unchecked" and out["_keep_draft"] is True
    assert gen.check_label({"check": out["check"]}) == "not fact-checked"


def test_check_answer_when_reviewer_gives_no_json() -> None:
    out = gen.check_answer(
        Script("??", "??"), "w", "r", "sys", "q", "answer", lambda m: None
    )
    assert out["check"]["status"] == "unchecked" and out["tldr"] == ""


def test_check_answer_when_judge_gives_no_json_shows_claims() -> None:
    review = json.dumps({"ok": False, "issues": ["wrong term", " "], "tldr": "Fact."})
    out = gen.check_answer(
        Script(review, "??", "??"), "w", "r", "sys", "q", "answer", lambda m: None
    )
    assert out["check"]["status"] == "disputed"
    assert out["check"]["open"] == ["wrong term"]
    assert out["review_issues"] == ["wrong term"] and out["tldr"] == "Fact."
    assert gen.check_label({"check": out["check"]}).startswith("open points")


def test_check_answer_short_revision_is_not_kept() -> None:
    review = json.dumps({"ok": False, "issues": ["wrong"], "tldr": "T."})
    agree = json.dumps({"verdicts": [{"n": 1, "valid": True}]})
    logs, log = _logs()
    out = gen.check_answer(
        Script(review, agree, "too short"), "w", "r", "sys", "q", "draft", log
    )
    assert out["_keep_draft"] is True and out["revised"] is False
    assert out["check"]["status"] == "disputed" and out["check"]["open"] == ["wrong"]
    assert "  revising (round 1): 1 error(s), 0 missing point(s), 0 unconfirmed" in logs
    assert "  revision too short; kept the first answer" in logs


def test_check_answer_revision_reviewed_without_reply_is_discarded() -> None:
    review = json.dumps({"ok": False, "issues": ["wrong"], "tldr": "T."})
    agree = json.dumps({"verdicts": [{"n": 1, "valid": True}]})
    logs, log = _logs()
    out = gen.check_answer(
        Script(review, agree, LONG, "??", "??"), "w", "r", "sys", "q", "draft", log
    )
    assert out["_keep_draft"] is True and not out["revised"]
    assert "  revision not better; kept the first answer" in logs


def test_revision_with_fewer_errors_is_kept_as_disputed() -> None:
    review = json.dumps({"ok": False, "issues": ["a", "b"], "tldr": "First."})
    agree2 = json.dumps(
        {"verdicts": [{"n": 1, "valid": True}, {"n": 2, "valid": True}]}
    )
    review2 = json.dumps({"ok": False, "issues": ["b"], "tldr": "The answer is ok"})
    agree1 = json.dumps({"verdicts": [{"n": 1, "valid": True}]})
    draft = 'draft\n```diagram\n{"kind": "flow"}\n```'
    claims_ok = json.dumps(
        {"claims": [{"n": 1, "verdict": "supported", "evidence": "knowledge"}]}
    )
    out = gen.check_answer(  # round 2 gets a too-short revision: round 1 stands
        Script(review, agree2, LONG, review2, agree1, claims_ok, "short"),
        "w", "r", "sys", "q", draft, lambda m: None,
    )  # fmt: skip
    assert out["revised"] and out["_keep_draft"] is False
    assert out["diagram"] == {"kind": "flow"}  # kept from the draft
    assert out["check"]["status"] == "disputed" and out["check"]["open"] == ["b"]
    assert out["tldr"] == "First."  # the second tldr is a critique: dropped


def test_check_label_for_every_status() -> None:
    assert gen.check_label({"revised": True}) == "revised after review"
    assert gen.check_label({}) == ""
    c = {"status": "verified", "reviewer": "r", "judge": "j", "rejected": ["x"]}
    assert gen.check_label({"check": c}) == (
        "fact-checked by r and j; 1 wrong reviewer claim(s) ignored"
    )
    c = {"status": "fixed", "confirmed": ["a", "b"]}
    assert (
        gen.check_label({"check": c}) == "2 confirmed error(s) fixed after cross-check"
    )


# ------------------------------------------------------------------ notes
NOTES = [
    {"file": "/n/a.md", "name": "a.md", "heading": "Raft", "text": " leader " * 5},
    {"file": "/n/b.md", "name": "b.md", "heading": "Logs", "text": "log text"},
]


def test_notes_block_respects_the_limit() -> None:
    full = gen.notes_block(NOTES, 10_000)
    assert full.startswith("[N1] a.md > Raft") and "[N2] b.md > Logs" in full
    cut = gen.notes_block(NOTES, 20)
    assert cut == "[N1] a.md > Raft\nlea" and "[N2]" not in cut


def test_review_notes_maps_ids_and_drops_bad_gaps() -> None:
    assert gen.review_notes(Script(), "w", PICK, {}, []) == []
    reply = json.dumps(
        {"gaps": ["junk", {"id": "N7", "problem": "x"}, {"id": "abc", "problem": "y"},
                  {"id": "[n2]", "problem": " stale ", "fix": " update "},
                  {"id": "1", "problem": "", "fix": "nothing"}]}
    )  # fmt: skip
    chat = Script(reply)
    pack = {"key_points": ["kp"], "questions": [{"q": "Q1", "tldr": "T1"}, {"q": "Q2"}]}
    gaps = gen.review_notes(chat, "w", PICK, pack, NOTES)
    assert gaps == [
        {"file": "/n/b.md", "heading": "Logs", "problem": "stale", "fix": "update"}
    ]
    user = chat.calls[0][1]
    assert "- kp\n- Q1: T1\n- Q2: " in user and "[N1] a.md > Raft" in user
    assert gen.review_notes(Script("x", "y"), "w", PICK, pack, NOTES) == []


def test_confirm_gaps_keeps_only_agreed_fixes() -> None:
    gaps = [
        {"file": "/n/a.md", "heading": "Raft", "problem": "p1", "fix": "f1"},
        {"file": "/n/b.md", "heading": "", "problem": "p2", "fix": "f2"},
    ]
    assert gen.confirm_gaps(Script(), "r", "w", PICK, [], NOTES, print) == []
    assert gen.confirm_gaps(Script(), "w", "w", PICK, gaps, NOTES, print) == gaps
    assert gen.confirm_gaps(Script(), "", "w", PICK, gaps, NOTES, print) == gaps
    logs, log = _logs()
    agree = json.dumps(
        {"verdicts": [{"n": 1, "valid": True}, {"n": 2, "valid": False}]}
    )
    chat = Script(agree)
    assert gen.confirm_gaps(chat, "r", "w", PICK, gaps, NOTES, log) == gaps[:1]
    assert "In /n/b.md: p2 Suggested fix: f2" in chat.calls[0][1]
    assert "  1 note fix(es) dropped: r disagreed" in logs
    assert gen.confirm_gaps(Script("?", "?"), "r", "w", PICK, gaps, NOTES, log) == []


def test_build_pack_with_notes_and_class_hint() -> None:
    pick = curriculum.Pick(LLD, "Parking lot", "manual")
    qs = [{"q": f"Q{i}", "level": lv} for i, lv in
          enumerate(("basic", "intermediate", "intermediate"))]  # fmt: skip
    outline = {"title": "Parking lot", "key_points": ["k"] * 10,
               "pitfalls": ["p"] * 9, "questions": qs}  # fmt: skip
    ok = json.dumps({"ok": True, "issues": [], "tldr": "Fine."})
    gaps = json.dumps({"gaps": [{"id": "N1", "problem": "old", "fix": "new"}]})
    agree = json.dumps({"verdicts": [{"n": 1, "valid": True}]})
    core = {
        "big_idea": "A parking lot object tracks free spots so cars park fast.",
        "problem": "Drivers circle the lot looking for a spot.",
        "naive": "Scan every spot each time a car arrives.",
        "breaks": "A full scan gets slow when the lot is large.",
        "fix": "Keep free spots in a list per size and take one.",
        "analogy": "A host at a restaurant with a list of free tables.",
        "analogy_limit": "Tables do not come in sizes like spots do.",
        "keep": ["Free list per size, so lookup is fast.",
                 "Release a spot on exit, so it is reused.",
                 "Size checks first, so a truck never takes a small spot."],
        "explain_back": "Why does a free list beat scanning every spot?",
    }  # fmt: skip
    replies = [json.dumps(outline), json.dumps(core)]
    for _ in range(3):
        replies += ["an answer", ok]
    replies += [gaps, agree]
    chat = Script(*replies)
    logs, log = _logs()
    pack = gen.build_pack(chat, "w", "r", pick, 3, log, NOTES, with_primer=False)
    assert "low-level design topic" in chat.calls[0][1]
    assert "The developer's own notes" in chat.calls[0][1]
    assert "The explanation:" in chat.calls[1][1]  # the two-minute core
    assert "low-level design topic" in chat.calls[2][1]
    assert len(pack["key_points"]) == 8 and len(pack["pitfalls"]) == 5
    assert pack["understand"]["from"] == "model"
    assert pack["understand"]["problems"] == []
    assert pack["notes"] == [
        {"file": "/n/a.md", "heading": "Raft", "score": 0},
        {"file": "/n/b.md", "heading": "Logs", "score": 0},
    ]
    assert pack["notes_review"] == [
        {"file": "/n/a.md", "heading": "Raft", "problem": "old", "fix": "new"}
    ]
    assert "reviewing your notes against the pack" in logs
    assert logs[0] == "outline: Parking lot (lld) with w; 2 note(s)"
