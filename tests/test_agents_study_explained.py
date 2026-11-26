# SPDX-License-Identifier: Apache-2.0
"""No repeats: across days (explained.py), inside a pack, and no wrong drafts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from workgraph.agents.study import check, models, notes_out, reader, render
from workgraph.agents.study import explained as ex
from workgraph.agents.study import understand as und

PRIMER = """### The problem
Turns are slow.

### The idea
Share the cache.

### Prerequisites
- **KV cache**: stores keys and values per token.
- **Load balancer**: sends each request to some machine.

### Glossary
- **Prefill**: reading the whole prompt once.
- **Shard**: one slice of the data.
"""


def _write(packs: Path, name: str, pack: dict[str, Any]) -> None:
    (packs / name).mkdir(parents=True)
    (packs / name / "pack.json").write_text(json.dumps(pack))


def _packs(tmp_path: Path) -> Path:
    packs = tmp_path / "packs"
    _write(packs, "2026-11-20-kv-cache", {
        "concept": "KV caching", "title": "KV caching",
        "primer": {"answer_md": "### Glossary\n- **Prefill**: read the prompt.\n",
                   "prerequisites": ["Attention"]},
    })  # fmt: skip
    _write(packs, "2026-11-24-distributed-kv", {
        "concept": "Distributed KV caching", "title": "Distributed KV caching",
        "primer": {"answer_md": PRIMER, "prerequisites": ["KV cache", "Load balancer"]},
    })  # fmt: skip
    return packs


def test_names_of_one_building_block_share_a_key() -> None:
    assert ex.key("KV cache") == ex.key("KV caches") == ex.key("KV caching (key-value)")
    assert ex.key("Load balancer") != ex.key("Load balancing policy")


def test_ledger_keeps_the_first_explanation_and_only_older_days(tmp_path: Path) -> None:
    seen = ex.ledger(_packs(tmp_path), "2026-11-26")
    assert seen[ex.key("prefill")].day == "2026-11-20"  # first explanation wins
    assert seen[ex.key("KV cache")].day == "2026-11-20"  # = "KV caching"
    assert seen[ex.key("shard")].title == "Distributed KV caching"
    assert ex.key("Attention") in seen
    assert ex.key("shard") not in ex.ledger(_packs(tmp_path / "b"), "2026-11-24")


def test_todays_own_concept_is_explained_in_full(tmp_path: Path) -> None:
    seen = ex.ledger(_packs(tmp_path), "2026-11-26")
    assert ex.key("KV caching") not in ex.known_for(seen, "KV cache")
    block = ex.prompt_block(seen)
    assert "Do not explain them again" in block and "- Prefill (2026-11-20)" in block
    assert ex.prompt_block({}) == ""


def test_dedupe_cuts_repeated_prerequisites_and_glossary(tmp_path: Path) -> None:
    seen = ex.ledger(_packs(tmp_path), "2026-11-26")
    new = PRIMER.replace("Shard", "Replica")
    md, cut = ex.dedupe(new, seen)
    assert cut == ["KV cache", "Load balancer", "Prefill"]
    assert "- **KV cache**: explained on 2026-11-20 (KV caching)." in md
    assert "stores keys and values" not in md
    assert "- **Replica**: one slice of the data." in md  # new: kept in full
    assert "Turns are slow." in md  # outside the two sections: untouched
    assert ex.dedupe(PRIMER, {}) == (PRIMER, [])


def test_answers_build_on_the_packs_own_basics() -> None:
    text = ex.pack_names(
        {"primer": {"prerequisites": ["KV cache"]}, "understand": {"big_idea": "B."}}
    )
    assert "(KV cache)" in text and "B." in text and "do not explain them again" in text
    assert ex.pack_names({}) == ""


def _core() -> dict[str, Any]:
    return {"big_idea": "Share it.", "problem": "Slow.", "fix": "Share.",
            "keep": ["a so b c d e f g", "b so c d e f g h", "c so d e f g h i"],
            "explain_back": "Why share?"}  # fmt: skip


def test_primer_drops_what_the_core_already_tells() -> None:
    pack = {"primer": {"answer_md": PRIMER}, "understand": _core()}
    md = und.primer_text(pack)
    assert "### The problem" not in md and "### The idea" not in md
    assert md.startswith("### Prerequisites")
    assert und.primer_text({"primer": {"answer_md": PRIMER}}) == PRIMER


# ------------------------------------------------------------------ failed answers
def _failed() -> dict[str, Any]:
    return {
        "q": "Why did throughput drop?",
        "level": "senior",
        "answer_md": "WRONG DRAFT about RDMA contention.",
        "tldr": "UNCHECKED TLDR",
        "check": {
            "status": "disputed",
            "open": ["It blames RDMA; prefill is the cause."],
        },
        "review_issues": ["It blames RDMA; prefill is the cause."],
    }


def test_a_failed_answer_is_never_shown_as_the_answer(tmp_path: Path) -> None:
    q = _failed()
    assert check.failed(q) and not check.failed({"check": {"status": "verified"}})
    pack = {"title": "T", "questions": [q], "models": {}}
    md = notes_out.note_markdown(pack, "2026-11-24", tmp_path)
    assert "What the check found wrong" in md and "prefill is the cause" in md
    assert "UNCHECKED TLDR" not in md
    assert f"<summary>{check.DRAFT_LABEL}</summary>" in md
    page = render.page(pack, "2026-11-24")
    assert 'class="draft"' in page and "UNCHECKED TLDR" not in page
    card = render.cards(pack, "2026-11-24")[1]
    assert "WRONG DRAFT" not in card and "failed checking" in card
    pdf = reader.html(pack, "2026-11-24")
    assert "WRONG DRAFT" not in pdf and "prefill is the cause" in pdf


def test_the_daily_run_rewrites_a_still_wrong_answer_once() -> None:
    panel = models.Roles("w", "r", "").reviewers
    assert panel.rewrite and not panel.lean().rewrite
