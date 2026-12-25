# SPDX-License-Identifier: Apache-2.0
"""The primer is written from its reference passages, and only a passage that
was given counts as a source (gate `grounded` failed 2026-12-15..22).

Offline: a scripted chat records the prompts; no model runs.
"""

from __future__ import annotations

import json
from typing import Any

from workgraph.agents.hub import claims
from workgraph.agents.hub.curriculum import Pick, Role
from workgraph.agents.study import generate as gen
from workgraph.agents.study import improve
from workgraph.agents.study.pack import check, refs

ROLE = Role("backend-senior", "Senior backend", "distributed systems", ("x",))
PASSAGES = [
    {
        "id": "R1",
        "title": "Blue-green deployments > How it works",
        "url": "https://example.org/blue-green",
        "tier": "expert",
        "text": "A blue-green deployment runs two identical environments and "
        "switches the router from the old one to the new one.",
    }
]
PRIMER_BODY = (
    "### The problem\nA release takes 10 minutes of downtime.\n\n"
    "### The idea\nRun two environments and switch the router [R1].\n\n"
    "### Prerequisites\n- **Router**: sends each request to one environment [R1].\n"
)


def _quiet(_: str) -> None:
    return None


class Recorder:
    """The reviewer always finds an error and the judge confirms it, so the
    check revises the primer and then rewrites it. Records the writer's
    prompts by kind."""

    def __init__(self) -> None:
        self.prompts: dict[str, list[str]] = {"draft": [], "revise": [], "rewrite": []}

    def __call__(self, model: str, system: str, user: str, max_tokens: int) -> str:
        if "check an interview answer" in user:
            return json.dumps({"ok": False, "issues": ["bad fact"], "tldr": "Core."})
        if "Another reviewer says" in user:
            return json.dumps({"verdicts": [{"n": 1, "valid": True, "why": "."}]})
        if "A reviewer found" in user:
            self.prompts["revise"].append(user)
            return PRIMER_BODY * 3
        if "kept failing a fact-check" in user:
            self.prompts["rewrite"].append(user)
            return PRIMER_BODY * 3
        if "The learner can program" in user:  # generate.PRIMER
            self.prompts["draft"].append(user)
            return PRIMER_BODY * 3
        return "{}"


PANEL = gen.Panel(["r1"], judge="j", rounds=1, rewrite=True)


def _all(chat: Recorder, kind: str) -> list[str]:
    assert chat.prompts[kind], f"no {kind} prompt was sent"
    return chat.prompts[kind]


def test_every_primer_version_is_asked_to_teach_from_the_passages() -> None:
    chat = Recorder()
    pick = Pick(ROLE, "Blue-green, canary and rolling deployments", "curriculum")
    gen.primer(chat, "w", PANEL, pick, _quiet, passages=PASSAGES)
    # before: only the draft had the citing rule; the revision and the rewrite
    # that replaced the primer on 5 of 7 days had none
    for kind in ("draft", "revise", "rewrite"):
        for prompt in _all(chat, kind):
            assert refs.CITE.strip() in prompt, kind
            assert "Teach from the reference passages above" in prompt, kind


def test_a_rewritten_primer_keeps_the_primer_sections() -> None:
    chat = Recorder()
    pick = Pick(ROLE, "Blue-green, canary and rolling deployments", "curriculum")
    gen.primer(chat, "w", PANEL, pick, _quiet, passages=PASSAGES)
    for prompt in _all(chat, "rewrite"):
        # before: an interview answer's sections (12-15, 12-16 primers)
        assert "### Follow-ups" not in prompt
        for head in ("The problem", "Mental model", "Glossary", "Think it through"):
            assert f"### {head}" in prompt


def test_improve_revises_the_primer_as_a_primer() -> None:
    """``study improve --failed`` re-checks the primer through ``recheck``."""
    chat = Recorder()
    pack: dict[str, Any] = {
        "concept": "Blue-green deployments",
        "primer": {"q": "The basics", "answer_md": PRIMER_BODY, "check": {}},
        "questions": [],
    }
    text = "## How it works\n" + PASSAGES[0]["text"] + " Blue-green deployments."
    docs = [refs.Doc("Blue-green deployments", PASSAGES[0]["url"], "expert", text)]
    improve.recheck(pack, improve.PRIMER, chat, "w", PANEL, "focus", _quiet, docs)
    for kind in ("revise", "rewrite"):
        for prompt in _all(chat, kind):
            assert "Teach from the reference passages above" in prompt, kind
    assert all("### Follow-ups" not in p for p in _all(chat, "rewrite"))


def test_answers_keep_todays_rewrite_and_revise_prompts() -> None:
    """An interview answer (no ``shape``/``rules``) gets the same text as before."""
    old = (
        "Write a new model answer from scratch, in Markdown, 300-500 words: a 1-2\n"
        'sentence direct answer, then "### How it works", "### Trade-offs", '
        '"### Example"\n(numbers you can check) and "### Follow-ups". '
        "It must make these points:"
    )
    text = check.REWRITE.format(
        q="Q", errors="- e", points="- p", evidence="", shape=check.ANSWER_SHAPE
    )
    assert old in text


# ------------------------------------------------------- the judge's citations
EVIDENCE = refs.block(PASSAGES) + "\n[S1] A dated source (x.org, 2026-12-23)\nText."


def _judge_says(rows: list[dict[str, Any]]) -> Any:
    def chat(model: str, system: str, user: str, max_tokens: int) -> str:
        return json.dumps({"claims": rows})

    return chat


def test_a_citation_of_a_passage_never_given_is_not_a_source() -> None:
    # 2026-12-22 primer: the judge cited S3..S24 for statements 3..24 with one
    # source given, and 22 of 24 claims counted as source-backed
    sentences = [f"Claim number {n} says something here." for n in range(1, 25)]
    chat = _judge_says(
        [
            {"n": n, "verdict": "supported", "evidence": f"S{n}", "why": "ok"}
            for n in range(1, 25)
        ]
    )
    rows = claims.judge(chat, "j", "Q", sentences, EVIDENCE, _quiet)
    assert rows is not None
    s = claims.summary(rows)
    assert s["sourced"] == 1 and s["cited"] == ["S1"]  # before: 24, S1..S24
    assert s["supported"] == 24  # still true from knowledge; not a source
    assert not claims.grounded(s)
    assert rows[5]["evidence"] == "knowledge"
    assert "S6, which was not given" in rows[5]["why"]


def test_a_given_passage_still_counts() -> None:
    chat = _judge_says(
        [
            {"n": 1, "verdict": "supported", "evidence": "R1", "why": "R1 says it"},
            {"n": 2, "verdict": "unsupported", "evidence": "R7", "why": "?"},
        ]
    )
    two = ["First claim is here ok.", "Second claim is here ok."]
    rows = claims.judge(chat, "j", "Q", two, EVIDENCE, _quiet)
    assert rows is not None
    assert [r["evidence"] for r in rows] == ["R1", "none"]
    assert claims.summary(rows)["sourced"] == 1
