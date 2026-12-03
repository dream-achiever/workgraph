# SPDX-License-Identifier: Apache-2.0
"""The two-minute "Understand it first" core (understand.py)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import generate as gen
from workgraph.agents.study import models, notes_out, reader, render, runner
from workgraph.agents.study import understand as und
from workgraph.agents.study.config import StudyConfig

# Cut from the 2026-11-24 pack the learner could not follow.
PRIMER = """### The problem
A legal assistant runs on 8 GPU machines. Each session holds 64 000 tokens of
history. A naive solution keeps a cache on each machine. That works only if the
same machine serves the user again, so most turns pay 13 s of prefill.

### The idea
**Distributed KV caching** adds a shared tier next to the machines.
**Analogy:** Think of a central library instead of a desk drawer. *Stops being
true* when the library is too small to hold all books.

### Mental model
1. Request arrives and the router picks a GPU.
2. The GPU looks in the shared cache and loads the saved state.
3. The GPU generates the first token at once.
"""

GOOD = {
    "big_idea": "Save the model's reading of a long chat once, so any machine "
    "can reuse it.",
    "problem": "A lawyer comes back to a chat with 64000 tokens of history.",
    "naive": "Keep the saved state on the machine that built it.",
    "breaks": "The next request often lands on another machine, which must "
    "re-read everything.",
    "fix": "Put the KV (key-value) state in a shared cache every machine can read.",
    "analogy": "A central library instead of a book in one desk drawer.",
    "analogy_limit": "A small library evicts books, and the machine re-reads.",
    "keep": [
        "Re-reading is slow, so saving the state pays off.",
        "Requests move between machines, so the saved state must be shared.",
        "Short histories are cheap to re-read, so loading pays off only for long ones.",
    ],
    "explain_back": "Why does a cache on each machine fail in a fleet?",
}


class Chat:
    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies)
        self.users: list[str] = []

    def __call__(self, model: str, system: str, user: str, max_tokens: int) -> str:
        self.users.append(user)
        if not self.replies:  # nothing scripted: the model gave no reply
            raise RuntimeError("no reply")
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, str) else json.dumps(reply)


def _pack() -> dict[str, Any]:
    return {
        "concept": "Distributed KV caching",
        "title": "Distributed KV caching",
        "primer": {"answer_md": PRIMER},
        "questions": [],
    }


# ------------------------------------------------------------------ gate
def test_a_plain_core_passes_the_gate() -> None:
    assert und.problems(GOOD, PRIMER, "Distributed KV caching") == []


def test_the_gate_names_every_broken_rule() -> None:
    bad = dict(GOOD)
    bad["naive"] = ""
    bad["breaks"] = " ".join(["word"] * 30) + "."
    bad["fix"] = "Use EFA for the transfer."
    bad["problem"] = "It takes 13 s, or 7 s on a p5."
    bad["keep"] = ["one", "A cache entry", "Prefill time, latency"]
    bad["explain_back"] = "Name the parts."
    out = " | ".join(und.problems(bad, PRIMER, "Distributed KV caching"))
    assert '"naive" is missing' in out
    assert '"breaks" has a 30-word sentence' in out
    assert 'spell out "EFA"' in out
    assert "numbers the explanation does not give: 5, 7" in out
    assert '"keep" has' not in out  # three items
    assert "keep item 3 must be a full sentence" in out  # a noun phrase
    assert '"explain_back" must be a question that asks why' in out


def test_numbers_match_however_they_are_written() -> None:
    assert und._numbers("64 000 tokens") == {"64000"} == und._numbers("64,000")


# ------------------------------------------------------------------ write
def test_write_keeps_a_core_that_passes_first_time() -> None:
    chat = Chat(GOOD)
    core = und.write(chat, "w", "sys", _pack(), lambda m: None)
    assert core["from"] == "model" and core["problems"] == []
    assert "64 000 tokens" in chat.users[0]  # built on the checked primer


def test_write_asks_once_more_with_the_broken_rules() -> None:
    long = dict(GOOD, explain_back="List the steps.")
    chat = Chat(long, GOOD)
    core = und.write(chat, "w", "sys", _pack(), lambda m: None)
    assert '"explain_back" must be a question' in chat.users[1]
    assert core["explain_back"] == GOOD["explain_back"] and core["problems"] == []


def test_write_fills_what_the_model_left_out_from_the_primer() -> None:
    chat = Chat(dict(GOOD, analogy="", keep=[]), dict(GOOD, analogy="", keep=[]))
    core = und.write(chat, "w", "sys", _pack(), lambda m: None)
    assert core["from"] == "model+primer"
    assert "central library" in core["analogy"]
    # primer steps are not causes and effects: never padded into "keep"
    assert all(und.keep_ok(k, und.source_of(_pack())) for k in core["keep"])
    assert und.usable(core)


def test_write_uses_the_primer_when_the_model_fails() -> None:
    chat = Chat(RuntimeError("down"))
    core = und.write(chat, "w", "sys", _pack(), lambda m: None)
    assert core["from"] == "primer" and und.usable(core)
    assert core["problem"].startswith("A legal assistant runs on 8 GPU machines.")
    assert "naive solution" in core["naive"]
    assert core["explain_back"].endswith("?")


def test_write_needs_some_text() -> None:
    assert und.write(Chat(), "w", "s", {"title": "X"}, lambda m: None) == {}


# ------------------------------------------------------------------ outline
def test_outline_schema_allows_every_field_the_pack_reads() -> None:
    # Structured output allows only listed fields: missing ones came back empty.
    props = gen.OUTLINE_SCHEMA["properties"]
    for field in ("one_liner", "why_it_matters", "key_points", "pitfalls",
                  "diagram", "comparison", "visuals", "questions"):  # fmt: skip
        assert field in props, field
    assert {"one_liner", "key_points"} <= set(gen.OUTLINE_SCHEMA["required"])


# ------------------------------------------------------------------ renderers
def _full() -> dict[str, Any]:
    pack = _pack()
    pack.update(understand=dict(GOOD), role_title="AI", models={}, one_liner="")
    return pack


def test_note_opens_with_the_core_and_has_no_empty_sections(tmp_path: Path) -> None:
    md = notes_out.note_markdown(_full(), "2026-11-24", tmp_path)
    assert md.index("## Understand it first") < md.index("## Basics first")
    assert "**Keep these 3:**" in md and "**Explain it back**" in md
    assert "## Why it matters" not in md and "## Key points" not in md
    assert "\n> \n" not in md  # no empty quote line


def test_old_pack_without_core_keeps_its_overview(tmp_path: Path) -> None:
    pack = dict(_pack(), one_liner="Share KV state.", key_points=["a"], models={})
    md = notes_out.note_markdown(pack, "2026-11-24", tmp_path)
    assert "> Share KV state." in md and "## Key points" in md
    assert "Understand it first" not in md


def test_page_cards_and_reader_lead_with_the_core() -> None:
    pack = _full()
    page = render.page(pack, "2026-11-24")
    assert "Understand it first" in page and "Keep these 3" in page
    assert "<h2>Key points</h2>" not in page
    assert "Keep these 3" in render.cards(pack, "2026-11-24")[0]
    assert "Keep these 3" in reader.html(pack, "2026-11-24")


# ------------------------------------------------------------------ backfill
def test_understand_step_fills_each_old_pack_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WORKGRAPH_BROWSER", str(tmp_path / "no-browser"))
    paths = HubPaths(tmp_path / "home")
    d = runner.packs_dir(paths) / "2026-11-24-distributed-kv-caching"
    d.mkdir(parents=True)
    (d / "pack.json").write_text(json.dumps(_pack()))
    roles = models.Roles("w", "r", "")
    logs: list[str] = []
    got = runner.understand_step(paths, StudyConfig(), roles, Chat(GOOD), logs.append)
    assert got == d
    saved = json.loads((d / "pack.json").read_text())
    assert saved["understand"]["big_idea"] == GOOD["big_idea"]
    assert saved["one_liner"] == GOOD["big_idea"]
    assert "Understand it first" in (d / "index.html").read_text()
    assert (
        runner.understand_step(paths, StudyConfig(), roles, Chat(), logs.append) is None
    )


def test_abbreviations_the_source_explains_are_spelled_out() -> None:
    nb = chr(0x2011)  # the non-breaking hyphen local models write
    src = f"cached key{nb}value (KV) states; EFA (Elastic Fabric Adapter); GPU (a p5)"
    assert und.expansions(src) == {"KV": "key value", "EFA": "Elastic Fabric Adapter"}
    core = und.spell_out(
        dict(GOOD, big_idea="KV caching is fast.", fix="KV wins."), src
    )
    assert core["big_idea"] == "KV (key value) caching is fast."
    assert core["fix"] == "KV wins."  # first use only
    assert und.spell_out({"big_idea": "ZQ is odd."}, src)["big_idea"] == "ZQ is odd."


def test_keep_items_with_invented_numbers_or_no_reason_are_dropped() -> None:
    src = "Alerts are grouped, so the commander sees one incident."
    assert und.keep_ok("Grouping alerts cuts noise, so triage is faster.", src)
    assert not und.keep_ok("Grouping cuts noise by 70-80 %, so triage is faster.", src)
    assert not und.keep_ok("Shared dashboards give every responder one view.", src)


def test_story_never_repeats_the_problem_as_why_it_breaks() -> None:
    core = dict(GOOD, breaks=GOOD["problem"])
    md = und.markdown(core)
    assert "Why it breaks" not in md and "The problem" in md
    pack = {"title": "X", "primer": {"answer_md": "### The problem\nServices "
            "fail and send 100 alerts per failure. Teams drown.\n### The idea\n"
            "Group the alerts."}}  # fmt: skip
    fb = und.fallback(pack)
    assert fb["breaks"] == "" or fb["breaks"] not in fb["problem"]


def test_a_sentence_cut_off_at_the_end_is_trimmed() -> None:
    cut = "- Be quick.\n- Decisions should be made quickly (target <5 min) and"
    assert und.trim_dangling(cut) == "- Be quick.\n"
    part = "Intro.\nGroup alerts. Then assign owners, and"
    assert und.trim_dangling(part) == "Intro.\nGroup alerts.\n"
    whole = "Group alerts and assign owners."
    assert und.trim_dangling(whole) == whole
    code = "```python\nx = (1,\n"
    assert und.trim_dangling(code) == code


def test_missing_story_parts_are_asked_for_alone() -> None:
    first = dict(GOOD, naive="", breaks="", analogy="", analogy_limit="")
    filled = {
        "naive": "Keep the state on the machine that built it.",
        "breaks": "The next request lands elsewhere, so that machine re-reads it all.",
        "analogy": "A shared library instead of a book in one desk drawer.",
        "analogy_limit": "A small library evicts books, and they are read again.",
    }
    chat = Chat(first, first, filled)  # the core, its one retry, then the fill
    core = und.write(chat, "w", "sys", _pack(), lambda m: None, ["helper"])
    assert und.missing(core) == []
    assert core["naive"] == filled["naive"] and core["tries"] == 0
    assert "Write ONLY" in chat.users[-1] and '"naive"' in chat.users[-1]


def test_a_helper_writes_the_core_when_the_writer_fails() -> None:
    chat = Chat(RuntimeError("down"), GOOD)
    core = und.write(chat, "w", "sys", _pack(), lambda m: None, ["helper"])
    assert core["from"] == "model" and und.missing(core) == []


def test_an_incomplete_story_is_retried_a_few_times_only() -> None:
    pack: dict[str, Any] = {
        "concept": "Distributed KV caching",
        "one_liner": "Share the saved reading of a long chat across machines.",
        "key_points": ["Requests move between machines, so state must be shared."],
    }  # no primer: nothing to cut a naive try or an analogy from
    for n in range(1, und.MAX_TRIES + 1):
        pack["understand"] = und.write(
            Chat(RuntimeError("down")), "w", "sys", pack, lambda m: None
        )
        assert pack["understand"]["tries"] == n
        assert und.needs_retry(pack) is (n < und.MAX_TRIES)


def test_a_filled_part_that_invents_a_number_is_not_kept() -> None:
    first = dict(GOOD, analogy="", analogy_limit="")
    chat = Chat(first, {"analogy": "Like 4096 librarians.", "analogy_limit": ""})
    core = und.write(chat, "w", "sys", _pack(), lambda m: None)
    assert "4096" not in core["analogy"]
