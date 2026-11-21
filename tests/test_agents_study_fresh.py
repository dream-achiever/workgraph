# SPDX-License-Identifier: Apache-2.0
"""Newest AI engineering concepts first: priority days, fresh concepts from
recent papers, dated sources shown to every model (ADR-0077 §12). No network."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import curriculum, fresh, notes_out, render
from workgraph.agents.study import generate as gen

TODAY = dt.date(2026, 11, 21)


def _roles(tmp_path: Path) -> dict[str, curriculum.Role]:
    return curriculum.load_roles(HubPaths(tmp_path))


# ------------------------------------------------------------------ schedule
def test_priority_roles_take_every_other_day() -> None:
    assert curriculum.schedule(["a", "b", "c"], ["a"]) == ["a", "b", "a", "c"]
    assert curriculum.schedule(["a", "b", "c"], ["b", "c"]) == ["b", "a", "c", "a"]
    assert curriculum.schedule(["a", "b"], []) == ["a", "b"]
    assert curriculum.schedule(["a"], ["a"]) == ["a"]


def test_priority_day_tries_fresh_first_then_curriculum(tmp_path: Path) -> None:
    roles = _roles(tmp_path)
    order = ["backend-senior", "ai-engineer"]
    src = [{"title": "P", "date": "2026-11-20", "url": "https://x", "abstract": ""}]
    asked: list[str] = []

    def fresh_ok(role: curriculum.Role, past: list[str]) -> tuple[str, list[Any]]:
        asked.append(role.id)
        return "Speculative decoding with draft heads", src

    pick = curriculum.next_concept(
        roles, order, [], priority=["ai-engineer"], fresh=fresh_ok
    )
    assert asked == ["ai-engineer"]  # day 0 belongs to the priority role
    assert pick.source == "fresh" and pick.sources == tuple(src)
    # a non-priority day never asks for fresh concepts
    pick2 = curriculum.next_concept(
        roles, order, [{"concept": "x"}], priority=["ai-engineer"], fresh=fresh_ok
    )
    assert pick2.role.id == "backend-senior" and asked == ["ai-engineer"]
    # nothing new: the curriculum is the fallback
    pick3 = curriculum.next_concept(
        roles, order, [], priority=["ai-engineer"], fresh=lambda r, p: ("", [])
    )
    assert pick3.role.id == "ai-engineer" and pick3.source == "curriculum"
    # an already studied concept is not repeated
    pick4 = curriculum.next_concept(
        roles,
        order,
        [{"concept": "Speculative decoding with draft heads"}, {"concept": "y"}],
        priority=["ai-engineer"],
        fresh=fresh_ok,
    )
    assert pick4.source == "curriculum"


# ------------------------------------------------------------------ grounding
def test_sources_reach_every_reviewer_and_the_judge() -> None:
    ctx = fresh.sources_block(
        [{"title": "New trick", "date": "2026-11-20", "url": "https://u",
          "abstract": "It works."}]
    )  # fmt: skip
    assert "[S1] New trick (2026-11-20, https://u)" in ctx
    assert fresh.sources_block([]) == ""
    seen: list[tuple[str, bool]] = []

    def chat(model: str, system: str, user: str, max_tokens: int) -> str:
        seen.append((model, "[S1] New trick" in user))
        if "Another reviewer says" in user:
            return json.dumps({"verdicts": [{"n": 1, "valid": False}]})
        return json.dumps({"ok": False, "issues": ["no such trick"], "tldr": "T."})

    res = gen.check_answer(chat, "W", ["A", "B"], "s", "Q", "Draft", print, ctx)
    assert res["check"]["rejected"] == ["no such trick"]
    assert seen and all(has for _, has in seen)  # A, B and judge W all saw it
    assert {m for m, _ in seen} == {"A", "B", "W"}


def test_sources_show_on_page_and_in_the_daily_note() -> None:
    pack = {
        "title": "T",
        "questions": [],
        "sources": [
            {"title": "Good", "date": "2026-11-20", "url": "https://hf.co/p/1"},
            {"title": "<b>Bad</b>", "date": "d", "url": "javascript:alert(1)"},
        ],
    }
    page = render.sources_html(pack)
    assert '<a href="https://hf.co/p/1">Good</a>' in page
    assert "javascript:" not in page and "&lt;b&gt;Bad" in page
    assert render.sources_html({"sources": []}) == ""
    md = notes_out.note_markdown(pack, "2026-11-21", Path("/notes/daily-study"))
    assert "## Sources (recent papers)" in md
    assert "- [S1] [Good](https://hf.co/p/1) (2026-11-20)" in md


# ------------------------------------------------------------------ config
def test_config_priority_and_fresh_days(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    cfg = cfgmod.StudyConfig(
        roles=["ai-engineer", "lld"], priority_roles=["ai-engineer"], fresh_days=14
    )
    cfgmod.save(paths, cfg)
    back = cfgmod.load(paths)
    assert back.priority_roles == ["ai-engineer"] and back.fresh_days == 14
    with pytest.raises(ValueError, match="not in roles"):
        cfgmod.StudyConfig(roles=["lld"], priority_roles=["ai-engineer"]).validate()
    with pytest.raises(ValueError, match="fresh_days"):
        cfgmod.StudyConfig(fresh_days=61).validate()
