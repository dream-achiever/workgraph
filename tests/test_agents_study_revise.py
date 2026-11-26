# SPDX-License-Identifier: Apache-2.0
"""REVISE.md: rebuild every concept from memory (ADR-0077 §31), and the daily
note asks for an answer before it shows one."""

from __future__ import annotations

import json
from pathlib import Path

from workgraph.agents.study import notes_out, revise

CORE = {
    "big_idea": "Spread keys so adding a server moves few of them.",
    "problem": "Adding a cache server remaps almost every key.",
    "naive": "Use key mod N to pick a server.",
    "breaks": "When N changes, nearly every key gets a new server.",
    "fix": "Put servers and keys on a ring; a key goes to the next server.",
    "explain_back": "Why does key mod N fail when you add a server?",
    "keep": [
        "Servers sit on a ring, so a new one takes keys from one neighbour only.",
        "Virtual nodes spread each server, so load evens out.",
        "Few keys move, so caches stay warm during scaling.",
    ],
}


def _pack(root: Path, name: str, **extra: object) -> None:
    d = root / name
    d.mkdir(parents=True)
    (d / "pack.json").write_text(json.dumps({"title": name[11:], **extra}))


def test_load_keeps_packs_with_a_core_newest_first(tmp_path: Path) -> None:
    _pack(tmp_path, "2026-11-19-hashing", understand=CORE)
    _pack(tmp_path, "2026-11-20-atm")  # no core: nothing to rebuild from
    _pack(tmp_path, "2026-11-24-kv", understand={**CORE, "explain_back": ""})
    (tmp_path / "2026-11-25-broken").mkdir()
    (tmp_path / "2026-11-25-broken" / "pack.json").write_text("{not json")
    got = revise.load(tmp_path)
    assert [e["name"] for e in got] == ["2026-11-24-kv", "2026-11-19-hashing"]
    assert revise.question(got[0]) == "Why does kv exist, and what breaks without it?"
    assert revise.question(got[1]) == CORE["explain_back"]


def test_markdown_asks_first_and_folds_hint_and_check(tmp_path: Path) -> None:
    _pack(tmp_path, "2026-11-19-hashing", understand=CORE)
    out = revise.markdown(revise.load(tmp_path))
    q = out.index(f"**{CORE['explain_back']}**")
    hint = out.index("<summary>Hint</summary>")
    check = out.index("<summary>Check your answer</summary>")
    assert q < hint < out.index(CORE["problem"]) < check
    assert check < out.index(CORE["breaks"]) and check < out.index(CORE["keep"][0])
    assert "[The day's note](2026-11-19-hashing.md)" in out
    assert out.count("<details>") == out.count("</details>") == 2
    assert "1 concept(s)." in out


def test_markdown_with_no_core_yet() -> None:
    assert "No concept has its two-minute core yet." in revise.markdown([])


def test_daily_note_keeps_the_tldr_inside_the_fold(tmp_path: Path) -> None:
    pack = {
        "title": "Raft",
        "questions": [
            {"q": "Why a majority?", "level": "basic", "tldr": "TLDR-TEXT",
             "answer_md": "BODY", "check": {"status": "verified"}},
        ],
    }  # fmt: skip
    md = notes_out.note_markdown(pack, "2026-11-26", tmp_path)
    think = md.index(notes_out.THINK_FIRST)
    fold = md.index("<summary>Answer</summary>")
    assert think < fold < md.index("TLDR-TEXT") < md.index("BODY")
    assert "rebuild it from memory](REVISE.md)" in notes_out.INDEX_HEAD


# --------------------------------------------- front page of the notes repo
def test_front_page_inserts_once_then_replaces_only_its_block(tmp_path: Path) -> None:
    readme = tmp_path / "README.md"
    readme.write_text("# Blogging Platform\n\nMy design.\n")
    one = notes_out.front_block("daily-study", "2026-11-26-go.md", "Go Basics")
    assert notes_out.front_page(tmp_path, one) == readme
    text = readme.read_text()
    assert text.startswith(notes_out.FRONT_START)
    assert "[Today: Go Basics](daily-study/2026-11-26-go.md)" in text
    assert "[Rebuild it from memory](daily-study/REVISE.md)" in text
    assert text.endswith("\n\n# Blogging Platform\n\nMy design.\n")
    two = notes_out.front_block("daily-study", "2026-11-27-raft.md", "Raft")
    notes_out.front_page(tmp_path, two)
    again = readme.read_text()
    assert "Go Basics" not in again and "Today: Raft" in again
    assert again.count(notes_out.FRONT_END) == 1
    assert again == two + "\n# Blogging Platform\n\nMy design.\n"
    notes_out.front_page(tmp_path, two)
    assert readme.read_text() == again  # same day: unchanged


def test_front_page_new_readme_and_broken_markers(tmp_path: Path) -> None:
    block = notes_out.front_block("my notes", "a b.md", "T")
    assert "(my%20notes/a%20b.md)" in block
    notes_out.front_page(tmp_path, block)
    assert (tmp_path / "README.md").read_text() == block
    broken = tmp_path / "x"
    broken.mkdir()
    (broken / "README.md").write_text(notes_out.FRONT_START + "\nno end\n")
    assert notes_out.front_page(broken, block) is None
    assert (broken / "README.md").read_text().endswith("no end\n")


def test_front_page_is_on_by_default_and_can_be_turned_off() -> None:
    from workgraph.agents.study import config as cfgmod

    assert cfgmod.StudyConfig().notes_front_page is True
    assert cfgmod.StudyConfig().to_json()["notes"]["front_page"] is True
    off = cfgmod._from_raw({"notes": {"front_page": False}})
    assert (
        off.notes_front_page is False and off.to_json()["notes"]["front_page"] is False
    )
