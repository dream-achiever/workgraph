# SPDX-License-Identifier: Apache-2.0
"""Primer claims are checked against a passage found for each claim, and
advice is not fact-checked (2026-12-09: 3 of 14 primer claims cited a source;
5 passages chosen for the question cannot back 14 statements, and 6 of the
14 were instructions no source can state)."""

from __future__ import annotations

import json
from typing import Any

from workgraph.agents.study import check, claims, refs


def test_advice_is_not_fact_checked_but_facts_are() -> None:
    lines = [
        "Use concrete numbers: % improvement, dollars saved, users affected.",
        "Discuss trade-offs such as performance versus cost.",
        "If exact numbers are unavailable, estimate and explain your reasoning.",
        "Aim for about three minutes in total.",
        "The core STAR method has four parts: situation, task, action, result.",
        "When a node fails, the leader steps down after its lease ends.",
        "Bar-raisers often probe deeper with follow-up questions.",
    ]
    assert claims.facts(lines) == lines[4:]


def test_questions_and_example_premises_are_not_fact_checked() -> None:
    """2026-12-15 primer: follow-up questions and "Assume ..." premises were
    judged unsupported, so no answer with them could be source-backed."""
    lines = [
        "How would you handle seat holds expiring?",
        "What if a user books seats in multiple shows simultaneously? [R1]",
        "*How to scale the cache for millions of concurrent reads?*",
        "Assume City A has 5 theaters, each with 3 screens and 200 seats.",
        "Suppose we choose N = 8 salted variants.",
        "*Scenario:* 10 k showtimes added nightly.",
        "Seat rows: 3,000 seats x 10 shows a day is 30,000 rows per city.",
        "A Redis hash per show keeps the seat map in one key.",
        "Assumptions about load must be stated before choosing a lock.",
    ]
    assert claims.facts(lines) == lines[6:]


def _p(text: str, url: str = "https://a.dev/x") -> dict[str, str]:
    return {"id": "R1", "title": "T", "url": url, "tier": "expert", "text": text}


def test_a_list_lead_in_is_not_fact_checked() -> None:
    """2026-12-19 pack: "A typical production pattern is:" was judged
    unsupported (no page states a lead-in) and alone kept the primer from
    being source-backed; the list items after it are still judged."""
    lines = [
        "A typical production pattern is:",
        "The steps below run in this order [R1]:",
        "The webhook endpoint validates TLS and checks the signature.",
        "A worker consumes the event from the queue.",
    ]
    assert claims.facts(lines) == lines[2:]


def test_one_passage_per_claim_numbered_after_the_question_passages() -> None:
    found = {
        "STAR has four parts.": [_p("STAR has four parts: S, T, A, R. " * 40)],
        "Leases need clocks.": [_p("already given"), _p("Leases rely on clocks.")],
        "Nothing matches.": [],
    }

    def find(c: str) -> list[dict[str, str]]:
        if c == "boom":
            raise OSError("offline")
        return found.get(c, [])

    have = [_p("already given")]
    got = refs.for_claims(find, ["boom", *found], have)
    assert [p["id"] for p in got] == ["R2", "R3"]
    assert len(got[0]["text"]) <= refs.CLAIM_CHARS + 2  # trimmed
    assert got[1]["text"] == "Leases rely on clocks."  # not the one given before
    assert len(refs.for_claims(find, list(found), [], k=1)) == 1  # capped


class Recorder:
    """Clean review; the claim judge sees the prompt and cites R2."""

    def __init__(self) -> None:
        self.claim_prompts: list[str] = []

    def __call__(self, model: str, system: str, user: str, max_tokens: int) -> str:
        if "check an interview answer" in user:
            return json.dumps({"ok": True, "issues": [], "must_cover": [],
                               "tldr": "Short."})  # fmt: skip
        if "fact-checker" in system:
            self.claim_prompts.append(user)
            n = len([x for x in user.splitlines() if x[:2].rstrip(".").isdigit()])
            return json.dumps({"claims": [
                {"n": i, "verdict": "supported", "evidence": "R2", "why": "."}
                for i in range(1, n + 1)]})  # fmt: skip
        return json.dumps({"verdicts": []})


def test_the_claim_judge_reads_the_per_claim_passages_and_they_are_kept() -> None:
    chat = Recorder()
    body = (
        "The STAR method has four parts: situation, task, action and result. "
        "Use concrete numbers wherever you can in every single story. " * 3
    )

    def find(c: str) -> list[dict[str, Any]]:
        return [_p("STAR names four parts: situation, task, action, result.")]

    meta = [{"id": "R1", "title": "Q", "url": "https://q.dev", "tier": "expert"}]
    res = check.check_answer(
        chat, "w", check.Panel(["r"], "j"), "sys", "Q?", body, lambda m: None,
        evidence="[R1] Q", evidence_meta=meta, claim_evidence=find,
    )  # fmt: skip
    prompt = chat.claim_prompts[0]
    assert "[R2]" in prompt and "STAR names four parts" in prompt
    assert "Use concrete numbers" not in prompt  # advice is not a claim
    c = res["check"]
    assert [e["id"] for e in c["evidence"]] == ["R1", "R2"]
    assert c["claims"]["sourced"] == c["claims"]["total"] > 0


def test_without_a_finder_the_check_is_unchanged() -> None:
    chat = Recorder()
    check.check_answer(
        chat, "w", check.Panel(["r"], "j"), "sys", "Q?",
        "The STAR method has four parts: situation, task, action and result. " * 3,
        lambda m: None, evidence="[R1] Q",
    )  # fmt: skip
    assert "[R2]" not in chat.claim_prompts[0]


SCENARIO = """### The problem
A new feature was rolled out to 20 % of traffic.
The overall error rate jumped from 0.5 % to 1.5 %.
A naive engineer would blame the new code and redeploy it again.
This breaks because the spike may come from a change that only hits the 20 % slice.

### Worked example
Segment A shows 300 errors out of 10,000 requests in the last hour.

### The idea
Retries with backoff spread 1,000 requests over 10 seconds [S1].
"""


def test_a_scenarios_made_up_numbers_are_not_judged_as_facts() -> None:
    from workgraph.agents.hub import claims as hubclaims

    split = hubclaims.split(SCENARIO)
    assert hubclaims.premises(SCENARIO) == {
        "A new feature was rolled out to 20 % of traffic.",
        "The overall error rate jumped from 0.5 % to 1.5 %.",
    }
    got = hubclaims.facts(split, body=SCENARIO)
    assert "A new feature was rolled out to 20 % of traffic." not in got
    assert any(c.startswith("This breaks because") for c in got)  # a reason: judged
    assert any(c.startswith("A naive engineer") for c in got)  # no number: judged
    assert any(c.startswith("Segment A shows 300") for c in got)  # derived: judged
    assert any(c.startswith("Retries with backoff") for c in got)
    assert hubclaims.facts(split) == [c for c in split if not hubclaims._not_fact(c)]


def test_no_scenario_section_means_no_premises() -> None:
    from workgraph.agents.hub import claims as hubclaims

    body = "### The idea\nA ring of 100 nodes holds 1,000 keys in all, spread evenly.\n"
    assert hubclaims.premises(body) == set()
    assert hubclaims.facts(hubclaims.split(body), body=body) == hubclaims.split(body)


def test_a_reference_list_entry_is_not_judged_as_a_fact() -> None:
    """2026-12-15 and 12-16 primers ended with a reference list the writer
    added ("- [R1] Hello Interview - Movie Ticket Booking Low Level Design");
    each entry was split into a "claim" no passage can state. A sentence that
    cites a passage at its end is still judged."""
    body = (
        "### The idea\n"
        "A seat hold expires after ten minutes so the seat returns to sale [R2].\n\n"
        "### References\n"
        "- [R1] Hello Interview - Movie Ticket Booking Low Level Design\n"
        "- [R2, R3] Thita - Design Movie Ticket Booking case study pages\n"
    )
    got = claims.facts(claims.split(body), body=body)
    assert got == [
        "A seat hold expires after ten minutes so the seat returns to sale [R2]."
    ]
