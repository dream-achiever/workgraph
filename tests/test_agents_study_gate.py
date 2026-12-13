"""The daily-pack gate (study/gate.py, skill study-daily-pack-first)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from workgraph.agents.study import gate

CHECK = {"status": "verified", "grounded": True, "judge_proven": True,
         "claims": {"total": 4, "sourced": 4}}  # fmt: skip


def _good(tmp: Path) -> dict[str, Any]:
    note = tmp / "note.md"
    note.write_text("# note\n", encoding="utf-8")
    return {
        "concept": "Consistent hashing",
        "source": "curriculum",
        "one_liner": "Keys and nodes share a ring, so few keys move.",
        "key_points": ["Adding 1 node moves about 1/N of the keys."],
        "primer": {
            "answer_md": "With N nodes about 1/N of keys move.",
            "check": CHECK,
        },
        "questions": [
            {"q": "a", "level": "basic", "check": CHECK},
            {"q": "b", "level": "senior", "check": CHECK},
        ],
        "understand": {
            "problem": "Adding a cache node remaps almost every key.",
            "naive": "Use the key's hash modulo the node count.",
            "breaks": "The modulus changes, so nearly every key moves.",
            "fix": "Place keys and nodes on one ring.",
            "analogy": "Seats around a round table.",
            "analogy_limit": "Real nodes have uneven capacity.",
        },
        "reading": [{"title": "Consistent hashing", "url": "https://x.example"}],
        "notes_write": {"file": str(note)},
    }


def test_a_good_pack_passes_every_check(tmp_path: Path) -> None:
    (tmp_path / "study.pdf").write_bytes(b"%PDF")
    results = gate.run(_good(tmp_path), [], tmp_path)
    assert [r.check for r in results] == list(gate.CHECKS)
    assert gate.passed(results), [r for r in results if not r.ok]


def test_each_failure_is_named(tmp_path: Path) -> None:
    pack = _good(tmp_path)
    pack["primer"]["check"] = {"status": "incomplete", "claims": {"total": 3}}
    pack["questions"] = [{"q": "x", "level": "intermediate"}] * 3
    pack["understand"]["naive"] = ""
    pack["concept"] = "Go programming: Hello World"
    pack["key_points"] = ["It cuts latency by 73%."]
    pack["reading"] = []
    bad = {r.check: r.detail for r in gate.run(pack, ["Go programming: Hello World"])}
    assert bad["checked"].startswith("primer incomplete")
    assert "no pages from your bookmarks" in bad["grounded"]
    assert "naive" in bad["scaffold"]
    assert bad["on_goal"].startswith("beginner topic")
    assert bad["fresh"] == "the same concept as an earlier pack"
    assert bad["numbers"] == "unsourced: 73"
    assert bad["ladder"].startswith("levels:")
    empty = tmp_path / "empty"
    empty.mkdir()
    assert gate.rendered(pack, empty).detail == "no study.pdf"


def test_report_counts_the_passing_streak(tmp_path: Path) -> None:
    days = (
        ("2026-12-01", "A thing"),
        ("2026-12-02", "Consistent hashing"),
        ("2026-12-03", "Bloom filters"),
    )
    for day, concept in days:
        d = tmp_path / f"{day}-x"
        d.mkdir()
        (d / "study.pdf").write_bytes(b"%PDF")
        pack = _good(tmp_path) | {"concept": concept}
        if day == "2026-12-01":
            pack["reading"] = []
        (d / "pack.json").write_text(json.dumps(pack), encoding="utf-8")
    rows, streak = gate.report(tmp_path)
    assert [r["ok"] for r in rows] == [False, True, True] and streak == 2
    assert not gate.unlocked(tmp_path)


def _cite(*urls: str) -> dict[str, Any]:
    ev = [{"id": f"R{i}", "url": u} for i, u in enumerate(urls)]
    return {**CHECK, "evidence": ev}


WIKI = "https://en.wikipedia.org/wiki/Consistent_hashing"
ARXIV = "https://arxiv.org/abs/1234.5678"
MINE = "https://blog.example/consistent-hashing"


def test_index_first_pack_mostly_title_search_not_grounded(tmp_path: Path) -> None:
    pack = _good(tmp_path)
    pack["index_first"] = True
    pack["primer"]["check"] = _cite(WIKI, MINE)
    pack["questions"][0]["check"] = _cite(ARXIV)
    r = gate.grounded(pack)
    assert not r.ok and "2 Wikipedia/arXiv vs 1 of your pages" in r.detail
    assert gate.source_mix(pack) == (1, 2)


def test_index_first_pack_from_your_pages_stays_grounded(tmp_path: Path) -> None:
    pack = _good(tmp_path)
    pack["index_first"] = True
    pack["primer"]["check"] = _cite(MINE, "https://other.example/ring")
    pack["questions"][1]["check"] = _cite(WIKI, MINE)  # one search hit, same page twice
    assert gate.grounded(pack).ok


def test_pack_without_index_first_keeps_the_old_rule(tmp_path: Path) -> None:
    # packs written before index_first (or with it off) are judged as before
    pack = _good(tmp_path)
    pack["primer"]["check"] = _cite(WIKI, ARXIV)
    assert gate.grounded(pack).ok
