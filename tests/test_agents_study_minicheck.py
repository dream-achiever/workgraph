"""Grounding check of cited passages (study/minicheck.py)."""

from __future__ import annotations

from workgraph.agents.study import minicheck, models
from workgraph.agents.study.check import Panel

EVIDENCE = (
    "Reference passages:\n\n"
    "[R1] Consistent hashing (expert, https://a.example/ch)\n"
    "Consistent hashing maps keys and nodes onto a ring, so adding a node moves "
    "only the keys between it and its neighbour.\n\n"
    "[R2] Virtual nodes (expert, https://b.example/vn)\n"
    "Each physical node owns many virtual nodes on the ring, which evens out "
    "the load across nodes.\n\n"
    "[N1] my notes > ring\nRings are always balanced.\n"
)


def _checker(truth: dict[str, bool]):
    calls: list[str] = []

    def chat(model: str, system: str, user: str, tokens: int) -> str:
        calls.append(user)
        doc, claim = user.split("\nClaim: ")
        for key, ok in truth.items():
            if key in claim and key in doc:
                return "Yes" if ok else "No"
        return "No"

    return chat, calls


def test_passages_keep_references_and_sources_but_never_notes() -> None:
    docs = minicheck.passages(EVIDENCE)
    assert sorted(docs) == ["R1", "R2"]
    assert "Rings are always balanced" not in docs["R2"]


def test_a_citation_the_source_does_not_state_is_unconfirmed() -> None:
    chat, _ = _checker({"virtual nodes": False})
    rows = [
        {"claim": "Virtual nodes remove all hot keys.", "verdict": "supported",
         "evidence": "R2", "why": ""},
    ]  # fmt: skip
    out = minicheck.apply(chat, "bespoke-minicheck", rows, EVIDENCE, lambda _m: None)
    assert out[0]["verdict"] == "unsupported"
    assert "R2 does not state this" in out[0]["why"]
    assert rows[0]["verdict"] == "supported"  # the input is not changed


def test_an_uncited_claim_a_passage_states_gets_that_citation() -> None:
    chat, _ = _checker({"adding a node moves only": True})
    rows = [
        {"claim": "With consistent hashing, adding a node moves only nearby keys "
         "on the ring.", "verdict": "unsupported", "evidence": "none", "why": ""},
        {"claim": "Modulo hashing is fine at any scale.", "verdict": "contradicted",
         "evidence": "knowledge", "why": "it remaps almost every key"},
    ]  # fmt: skip
    out = minicheck.apply(chat, "bespoke-minicheck", rows, EVIDENCE, lambda _m: None)
    assert (out[0]["verdict"], out[0]["evidence"]) == ("supported", "R1")
    assert out[1] == rows[1]  # a confirmed error is never touched


def test_a_failed_call_changes_nothing() -> None:
    def broken(*_a: object) -> str:
        raise RuntimeError("outside model hours")

    rows = [{"claim": "Virtual nodes even out load across nodes.",
             "verdict": "supported", "evidence": "R2", "why": ""}]  # fmt: skip
    assert minicheck.apply(broken, "m", rows, EVIDENCE, lambda _m: None) == rows
    assert minicheck.apply(broken, "", rows, EVIDENCE, lambda _m: None) == rows


def test_the_checker_is_never_a_writer_reviewer_or_judge() -> None:
    installed = [
        {"name": "bespoke-minicheck:latest", "size": 9_000_000_000},
        {"name": "gpt-oss:20b", "size": 13_000_000_000},
        {"name": "qwen3.5:9b", "size": 7_600_000_000},
        {"name": "gemma4:12b", "size": 7_700_000_000},
    ]
    roles = models.pick(installed, {}, size=0)
    assert roles.grounder == "bespoke-minicheck:latest"
    assert "bespoke-minicheck:latest" not in (roles.writer, roles.judge)
    assert "bespoke-minicheck:latest" not in roles.panel
    assert "bespoke-minicheck:latest" not in models.chat_models(installed)
    assert roles.reviewers.grounder == "bespoke-minicheck:latest"
    assert roles.reviewers.lean().grounder == "bespoke-minicheck:latest"


def test_panel_keeps_the_grounder_through_its_variants() -> None:
    p = Panel(["a", "b"], "j", grounder="g")
    assert p.thorough().grounder == p.only(["c"]).grounder == "g"
