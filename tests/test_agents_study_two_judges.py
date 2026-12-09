# SPDX-License-Identifier: Apache-2.0
"""Two-judge agreement (ADR-0077 §21): no single local judge passed the gate
(2026-12-09: gemma4:12b claim precision 0.83 < 0.85), so no daily pack could
ever be source-backed. Two judges that must agree are proven on their pair
numbers, measured by ``study eval``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import check, claims, evals, models


def _row(verdict: str, evidence: str = "none", why: str = "") -> dict[str, str]:
    return {"claim": "c", "verdict": verdict, "evidence": evidence, "why": why}


# ------------------------------------------------------------ merging verdicts
def test_a_claim_is_an_error_or_true_only_when_both_judges_say_so() -> None:
    a = [_row("contradicted", why="a"), _row("supported", "R1"), _row("supported")]
    b = [_row("contradicted"), _row("contradicted"), _row("supported", "S2")]
    got = claims.agree(a, b)
    assert [r["verdict"] for r in got] == ["contradicted", "unsupported", "supported"]
    assert got[0]["why"] == "a" and "disagree" in got[1]["why"]
    assert got[2]["evidence"] == "S2" and claims.sourced(got[2])  # a cited passage
    # a claim the second judge never ruled on is not settled
    assert claims.agree([_row("supported", "R1")], [])[0]["verdict"] == "unsupported"


# ------------------------------------------------------------- pair numbers
def _case(cid: str) -> evals.Case:
    return evals._parse(
        {
            "id": cid,
            "q": "Q?",
            "answer": "Raft needs a quorum. Paxos has two phases. Leases need clocks.",
            "errors": [{"claim": "Paxos has two phases", "keywords": ["paxos"]}],
            "false_claim": "Raft has no leader.",
        },
        "test",
    )


def _data(cases: list[evals.Case], a: dict[str, Any], b: dict[str, Any]) -> dict:
    def rows(spec: dict[str, Any]) -> dict[str, Any]:
        return {
            c.id: {
                "digest": c.digest,
                "judge": {"answered": True, "right": 1, "total": 2,
                          "false_rejected": spec["rejects"]},
                "claims": {"answered": True, "flagged": spec["flagged"]},
            }
            for c in cases
        }  # fmt: skip

    return {"models": {"a": rows(a), "b": rows(b)}}


def test_pair_rejects_when_either_rejects_and_flags_only_what_both_flag() -> None:
    cases = [_case(f"c{n}") for n in range(models.MIN_EVAL_CASES)]
    # a flags the planted error (sentence 1) and a true one (0); b only the error
    data = _data(
        cases,
        {"rejects": False, "flagged": [[0, -1], [1, 0]]},
        {"rejects": True, "flagged": [[1, 0]]},
    )
    p = evals.pair_summary(HubPaths(Path("/x")), "a", "b", cases, data)
    assert p["false_rejection"] == 1.0  # b rejects: the pair does not confirm it
    assert p["claim_precision"] == 1.0  # only the shared, right flag counts
    assert p["claim_cases"] == len(cases) and models.proven_pair(p)


def test_a_pair_with_too_few_cases_is_not_proven() -> None:
    cases = [_case("c0")]
    data = _data(
        cases,
        {"rejects": True, "flagged": [[1, 0]]},
        {"rejects": True, "flagged": [[1, 0]]},
    )
    p = evals.pair_summary(HubPaths(Path("/x")), "a", "b", cases, data)
    assert not models.proven_pair(p)


def test_claims_rows_from_before_pairs_are_measured_again() -> None:
    case = _case("c0")
    old = {"digest": case.digest, "claims": {"answered": True, "contradicted": 1}}
    data = {"models": {"a": {"c0": old}}}
    assert ("a", case, "claims") in evals.pending(data, [case], ["a"])


# ------------------------------------------------------------- choosing them
INSTALLED = [
    {"name": "gpt-oss:20b", "size": 20},
    {"name": "gemma4:12b", "size": 12},
    {"name": "qwen3.5:9b", "size": 9},
    {"name": "qwen3.5:4b", "size": 4},
]
EVALS = {
    "gemma4:12b": {"cases": 60, "claim_cases": 60, "judge": 0.9,
                   "false_rejection": 0.88, "claim_precision": 0.83},
    "qwen3.5:9b": {"cases": 60, "claim_cases": 60, "judge": 0.67,
                   "false_rejection": 0.82, "claim_precision": 0.74},
    "qwen3.5:4b": {"cases": 60, "claim_cases": 60, "judge": 0.62,
                   "false_rejection": 0.88, "claim_precision": 0.72},
}  # fmt: skip
GOOD = {"cases": 60.0, "claim_cases": 60.0, "false_rejection": 0.95,
        "claim_precision": 0.93}  # fmt: skip


def test_without_pair_data_nothing_changes() -> None:
    roles = models.pick(INSTALLED, {}, None, 2, EVALS)
    assert roles.judge == "gemma4:12b" and not roles.judge_proven
    assert roles.judge2 == "" and roles.reviewers.judge2 == ""


def test_a_proven_pair_adds_the_second_judge_and_proves_the_judging() -> None:
    def pairs(a: str, b: str) -> dict[str, float]:
        return GOOD if {a, b} == {"gemma4:12b", "qwen3.5:9b"} else {}

    roles = models.pick(INSTALLED, {}, None, 2, EVALS, pairs)
    assert roles.judge == "gemma4:12b" and roles.judge2 == "qwen3.5:9b"
    assert roles.judge_proven and roles.reviewers.judge2 == "qwen3.5:9b"
    assert roles.reviewers.only(["x"]).judge2 == "qwen3.5:9b"  # kept on copies


def test_the_writer_is_never_the_second_judge() -> None:
    roles = models.pick(
        INSTALLED, {"judge2": "gpt-oss:20b"}, None, 2, EVALS, lambda a, b: GOOD
    )
    assert roles.judge2 != "gpt-oss:20b"


def test_a_judge_proven_alone_needs_no_second_one() -> None:
    proven = {**EVALS, "gemma4:12b": {**EVALS["gemma4:12b"], "claim_precision": 0.9}}
    roles = models.pick(INSTALLED, {}, None, 2, proven, lambda a, b: GOOD)
    assert roles.judge_proven and roles.judge2 == ""


# -------------------------------------------------------------- the check
class TwoJudges:
    """The reviewer finds "wrong claim"; judge ``j`` confirms it, ``k`` not."""

    def __call__(self, model: str, system: str, user: str, max_tokens: int) -> str:
        if "check an interview answer" in user:
            return json.dumps({"ok": False, "issues": ["wrong claim"],
                               "must_cover": [], "tldr": "Short."})  # fmt: skip
        if "Another reviewer says" in user:
            return json.dumps(
                {"verdicts": [{"n": 1, "valid": model == "j", "why": "."}]}
            )
        if "Fix every" in user or "Errors (fix each)" in user:
            return "A corrected answer that is long enough to keep. " * 8
        return json.dumps({"claims": []})


def _check(panel: check.Panel) -> dict[str, Any]:
    return check.check_answer(
        TwoJudges(), "w", panel, "sys", "Q?", "An answer. " * 60, lambda m: None
    )


def test_an_issue_is_confirmed_only_when_both_judges_confirm_it() -> None:
    one = _check(check.Panel(["r"], "j"))["check"]
    assert one["confirmed"] == ["wrong claim"]  # one judge: confirmed (as before)
    two = _check(check.Panel(["r"], "j", judge2="k"))["check"]
    assert two["confirmed"] == [] and "wrong claim" in two["rejected"]
    assert two["judge2"] == "k" and two["status"] == "verified"
