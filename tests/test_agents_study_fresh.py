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


def _small() -> dict[str, curriculum.Role]:
    return {
        "be": curriculum.Role("be", "Backend", "", ("B1", "B2", "B3"), ("backend",)),
        "ai": curriculum.Role("ai", "AI", "", ("A1", "A2"), ("ai",)),
    }


def test_ai_alternates_with_the_rest_until_its_curriculum_is_covered() -> None:
    roles, asked = _small(), []

    def fresh_ok(role: curriculum.Role, past: list[str]) -> tuple[str, list[Any]]:
        asked.append(role.id)
        return "Speculative decoding with draft heads", []

    hist: list[dict[str, str]] = []
    for _ in range(4):
        p = curriculum.next_concept(roles, ["be", "ai"], hist, priority=["ai"],
                                    fresh=fresh_ok)  # fmt: skip
        hist.append({"concept": p.concept, "role": p.role.id})
    # AI, other, AI, other: the AI curriculum first, news never jumps it
    assert [h["concept"] for h in hist] == ["A1", "B1", "A2", "B2"]
    assert asked == []


def test_after_the_ai_curriculum_the_plain_rotation_and_fresh_concepts() -> None:
    roles = _small()
    src = [{"title": "P", "date": "2026-11-20", "url": "https://x", "abstract": ""}]
    hist = [{"concept": c} for c in ("A1", "B1", "A2")]
    assert curriculum.uncovered(roles, ["ai"], {"a1", "a2"}) == []
    # covered: order ["be", "ai"] again, day 3 -> "ai", which has nothing left
    pick = curriculum.next_concept(roles, ["be", "ai"], hist, priority=["ai"],
                                   fresh=lambda r, p: ("Draft heads", src))  # fmt: skip
    assert pick.role.id == "ai" and pick.source == "fresh"
    assert pick.sources == tuple(src)
    # nothing new and no proposer: the role says it is done
    with pytest.raises(ValueError, match="every concept studied"):
        curriculum.next_concept(roles, ["be", "ai"], hist, priority=["ai"],
                                fresh=lambda r, p: ("", []))  # fmt: skip
    # a non-priority role with concepts left never asks for fresh ones
    pick2 = curriculum.next_concept(roles, ["be", "ai"], hist[:2], priority=["ai"],
                                    fresh=lambda r, p: ("X", []))  # fmt: skip
    assert pick2.concept == "A2"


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
    # news is evidence only unless asked for: no news-picked study days
    from workgraph.agents.study import runner

    assert back.news_topics is False
    assert (
        runner.fresh_picker(paths, back, print, "w", dt.datetime.now(), print) is None
    )
    back.news_topics = True
    cfgmod.save(paths, back)
    assert cfgmod.load(paths).news_topics is True
    assert runner.fresh_picker(paths, back, print, "w", dt.datetime.now(), print)
    with pytest.raises(ValueError, match="not in roles"):
        cfgmod.StudyConfig(roles=["lld"], priority_roles=["ai-engineer"]).validate()
    with pytest.raises(ValueError, match="fresh_days"):
        cfgmod.StudyConfig(fresh_days=61).validate()
