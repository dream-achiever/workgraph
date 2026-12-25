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


class _Guardian:
    """Granite Guardian over custom roles: "Yes" means NOT grounded."""

    def __init__(self, grounded: dict[str, bool]) -> None:
        self.grounded = grounded
        self.sent: list[list[dict[str, str]]] = []

    def __call__(self, model: str, system: str, user: str, tokens: int) -> str:
        raise AssertionError("Guardian needs its own roles, not system + user")

    def messages(self, model: str, msgs: list[dict[str, str]], tokens: int) -> str:
        self.sent.append(msgs)
        doc, claim = msgs[1]["content"], msgs[2]["content"]
        for key, ok in self.grounded.items():
            if key in claim and key in doc:
                return "No" if ok else "Yes"
        return "Yes"


def test_guardian_gets_its_groundedness_roles_and_its_answer_is_inverted() -> None:
    g = _Guardian({"ring": True, "balanced": False})
    rows = [
        {"claim": "Keys sit on a ring.", "verdict": "supported", "evidence": "R1"},
        {"claim": "Loads are balanced.", "verdict": "supported", "evidence": "R1"},
    ]
    out = minicheck.apply(g, "granite3-guardian:2b", rows, EVIDENCE, lambda _m: None)
    assert [r["verdict"] for r in out] == ["supported", "unsupported"]
    sent = g.sent[0]
    assert [m["role"] for m in sent] == ["system", "context", "assistant"]
    assert sent[0]["content"] == "groundedness"  # exact: its template matches it
    assert sent[1]["content"].startswith("Current date and time on this computer:")
    assert sent[2]["content"] == "Keys sit on a ring."


def test_guardian_without_custom_roles_checks_nothing() -> None:
    def plain(model: str, system: str, user: str, tokens: int) -> str:
        raise AssertionError("must not be called")

    rows = [{"claim": "Keys sit on a ring.", "verdict": "supported", "evidence": "R1"}]
    assert minicheck.apply(plain, "granite3-guardian:2b", rows, EVIDENCE, print) == rows


def test_guardian_is_picked_before_minicheck_and_the_larger_size_first() -> None:
    names = ["bespoke-minicheck:latest", "granite3-guardian:2b", "granite3-guardian:8b"]
    assert minicheck.pick(names) == "granite3-guardian:8b"
    assert minicheck.pick(["bespoke-minicheck:latest", "qwen3.5:9b"]) == (
        "bespoke-minicheck:latest"
    )
    assert minicheck.pick(["qwen3.5:9b"]) == ""
    installed = [
        {"name": "granite3-guardian:2b", "size": 2_700_000_000},
        {"name": "gpt-oss:20b", "size": 13_000_000_000},
        {"name": "gemma4:12b", "size": 7_700_000_000},
    ]
    roles = models.pick(installed, {}, size=0)
    assert roles.grounder == "granite3-guardian:2b"
    assert "granite3-guardian:2b" not in (roles.writer, roles.judge)
    assert "granite3-guardian:2b" not in models.chat_models(installed)


class _Guardian4(_Guardian):
    """Granite Guardian 4.x: the passage is a ``document`` message, the answer
    a ``<score>`` tag ("yes" still means NOT grounded)."""

    def messages(self, model: str, msgs: list[dict[str, str]], tokens: int) -> str:
        assert tokens >= 16, "the score tag needs more than 8 tokens"
        word = super().messages(model, msgs, tokens).lower()
        return f"\n<score> {word} </score>"


def test_guardian_4_gets_a_document_role_and_its_score_tag_is_read() -> None:
    g = _Guardian4({"ring": True, "balanced": False})
    rows = [
        {"claim": "Keys sit on a ring.", "verdict": "supported", "evidence": "R1"},
        {"claim": "Loads are balanced.", "verdict": "supported", "evidence": "R1"},
    ]
    out = minicheck.apply(g, "granite4.1-guardian:8b", rows, EVIDENCE, lambda _m: None)
    assert [r["verdict"] for r in out] == ["supported", "unsupported"]
    assert [m["role"] for m in g.sent[0]] == ["system", "document", "assistant"]


def test_every_guardian_generation_is_a_grounder_never_a_chat_model() -> None:
    from workgraph.agents.localmodels.router import is_checker

    for name in ("granite3-guardian:2b", "granite4.1-guardian:8b", "granite4-guardian"):
        assert minicheck.is_guardian(name) and minicheck.is_grounder(name)
        assert is_checker(name)
    for name in ("granite3.3:8b", "granite4:3b", "qwen3.5:9b"):
        assert not minicheck.is_grounder(name) and not is_checker(name)
    installed = [
        {"name": "granite4.1-guardian:8b", "size": 6_900_000_000},
        {"name": "granite3-guardian:2b", "size": 2_700_000_000},
        {"name": "qwen3.5:9b", "size": 7_600_000_000},
        {"name": "qwen3.5:4b", "size": 4_000_000_000},
    ]
    roles = models.pick(installed, {}, size=0)
    assert roles.grounder == "granite4.1-guardian:8b"
    assert "granite4.1-guardian:8b" not in models.chat_models(installed)
    assert "granite4.1-guardian:8b" not in (roles.writer, roles.reviewer, roles.judge)
    assert "granite4.1-guardian:8b" not in roles.panel


def test_newer_guardian_generation_is_picked_before_a_larger_older_one() -> None:
    names = ["granite3-guardian:8b", "granite4.1-guardian:8b", "granite3-guardian:2b"]
    assert minicheck.pick(names) == "granite4.1-guardian:8b"


def test_a_claim_the_judge_cited_wrongly_keeps_the_passage_that_states_it() -> None:
    """2026-12-21 primer: the checker dropped 15 cited claims and each was
    dropped without trying the passage found for the claim's own words: 4 of
    16 stayed sourced. A claim a passage really states keeps that passage;
    the checker still decides."""
    chat, calls = _checker({"virtual nodes": True})
    rows = [
        {"claim": "Each physical node owns many virtual nodes on the ring.",
         "verdict": "supported", "evidence": "R1", "why": ""},
    ]  # fmt: skip
    out = minicheck.apply(chat, "bespoke-minicheck", rows, EVIDENCE, lambda _m: None)
    assert (out[0]["verdict"], out[0]["evidence"]) == ("supported", "R2")
    assert "R2 states this" in out[0]["why"]
    assert len(calls) == 2  # R1 (cited, refused), then R2


def test_the_writers_own_marker_is_tried_when_the_words_barely_match() -> None:
    """The writer cited [R2] at the sentence; one shared word is too few for a
    word match, so only the writer's marker leads the checker to R2."""
    chat, calls = _checker({"evens": True})
    rows = [
        {"claim": "Spreading ownership evens things [R2].",
         "verdict": "supported", "evidence": "R1", "why": ""},
    ]  # fmt: skip
    out = minicheck.apply(chat, "bespoke-minicheck", rows, EVIDENCE, lambda _m: None)
    assert (out[0]["verdict"], out[0]["evidence"]) == ("supported", "R2")
    assert len(calls) == 2


def test_a_claim_no_passage_states_is_still_unconfirmed() -> None:
    chat, _ = _checker({})
    rows = [
        {"claim": "Consistent hashing nodes were invented on a ring in 1997.",
         "verdict": "supported", "evidence": "R1", "why": ""},
    ]  # fmt: skip
    out = minicheck.apply(chat, "bespoke-minicheck", rows, EVIDENCE, lambda _m: None)
    assert out[0]["verdict"] == "unsupported"
    assert "R1 does not state this" in out[0]["why"]
