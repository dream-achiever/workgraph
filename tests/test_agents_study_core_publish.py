# SPDX-License-Identifier: Apache-2.0
"""The two-minute core is written, or its empty story fields refilled,
before a pack is published (runner.core_before_publish): packs went out with
an empty scaffold (11-29, 12-02) and failed the gate. No real model."""

from __future__ import annotations

import json
from typing import Any

from workgraph.agents.study import gate, models, runner, understand

ROLES = models.Roles("w", "r", "e")
FULL = {
    "big_idea": "Split work so no node waits for another.",
    "problem": "Every request waits on one busy leader node all day.",
    "naive": "Add a bigger leader machine and hope it keeps up.",
    "breaks": "One machine still serialises every write, so the queue grows.",
    "fix": "Spread writes over many leaders, each owning one key range.",
    "analogy": "Several checkout lanes instead of one longer lane.",
    "analogy_limit": "Lanes never need to agree; key ranges sometimes must.",
    "keep": [],
    "explain_back": "Why?",
}


def _chat(reply: dict[str, Any], calls: list[str]) -> Any:
    def chat(model: str, _system: str, _user: str, _tokens: int) -> str:
        calls.append(model)
        return json.dumps(reply)

    return chat


def _pack(core: dict[str, Any] | None = None) -> dict[str, Any]:
    pack: dict[str, Any] = {
        "concept": "Sharding writes",
        "title": "Sharding writes",
        "one_liner": "",
        "primer": {"answer_md": "## The problem\nOne leader is slow.", "status": "ok"},
        "questions": [],
    }
    if core is not None:
        pack["understand"] = core
    return pack


def test_complete_core_is_left_alone_and_no_model_runs() -> None:
    calls: list[str] = []
    pack = _pack({**FULL, "primer_sha": understand.primer_sha(_pack())})
    runner.core_before_publish(pack, None, ROLES, _chat({}, calls), print)
    assert calls == [] and pack["understand"]["problem"] == FULL["problem"]


def test_missing_core_is_written_before_publishing() -> None:
    calls: list[str] = []
    pack = _pack()
    runner.core_before_publish(pack, None, ROLES, _chat(FULL, calls), print)
    assert calls and calls[0] == "w"
    assert gate.scaffold(pack).ok, gate.scaffold(pack).why
    assert pack["one_liner"]  # taken from the core's big idea


def test_a_model_failure_never_loses_the_pack() -> None:
    def boom(*_a: Any, **_k: Any) -> str:
        raise RuntimeError("model refused")

    pack = _pack({"problem": "x"})
    runner.core_before_publish(pack, None, ROLES, boom, print)
    assert pack["concept"] == "Sharding writes"


def test_revisit_refills_empty_fields_from_the_primer_without_a_model() -> None:
    calls: list[str] = []
    primer = (
        "## The problem\nEvery write waits on one leader. Users see slow saves. "
        "The naive fix is a bigger machine. It breaks because one machine still "
        "serialises writes.\n"
        "## The idea\nGive each leader one key range. **Analogy:** more checkout "
        "lanes. *Stops being true* when ranges must agree."
    )
    pack = _pack({**FULL, "naive": "", "breaks": "", "analogy_limit": ""})
    pack["primer"] = {"answer_md": primer, "status": "ok"}
    logs: list[str] = []
    runner.core_before_publish(
        pack, None, ROLES, _chat({}, calls), logs.append, model=False
    )
    core = pack["understand"]
    assert calls == []
    assert core["naive"] and core["breaks"] and core["analogy_limit"]
    assert core["problem"] == FULL["problem"]  # a written field is never replaced
    assert "refilled from the primer" in logs[-1]
