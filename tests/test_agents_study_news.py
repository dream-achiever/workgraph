# SPDX-License-Identifier: Apache-2.0
"""New AI developments improve packs already studied (news.py). No network."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import improve, news
from workgraph.agents.study.feeds import Item

NOW = dt.datetime(2026, 11, 25, 10, 0)
TODAY = NOW.date()


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    return HubPaths(tmp_path)


def _quiet(_: str) -> None:
    pass


def _pack(packs: Path, name: str, role: str, concept: str) -> Path:
    d = packs / name
    d.mkdir(parents=True)
    check = {"status": "verified", "version": 99, "reviewers": ["r"]}
    q = {"q": "How does it work?", "answer_md": "Like this.", "check": check}
    (d / "pack.json").write_text(
        json.dumps({"concept": concept, "role": role, "questions": [q, {"q": "x"}]})
    )
    return d


def _item(title: str, tier: str = "official", source: str = "lab") -> Item:
    return Item(source, tier, title, f"https://e.com/{title.replace(' ', '-')}",
                TODAY - dt.timedelta(days=1), summary="what changed")  # fmt: skip


def _cfg() -> cfgmod.StudyConfig:
    return cfgmod.StudyConfig(priority_roles=["ai-engineer"], fresh_days=14)


def _get(url: str, *a: Any, **k: Any) -> Any:
    raise OSError("offline in tests")


class MatchChat:
    def __init__(self, reply: dict[str, Any]) -> None:
        self.reply, self.calls = reply, 0

    def __call__(self, model: str, system: str, user: str, n: int) -> str:
        self.calls += 1
        return json.dumps(self.reply)


def test_news_marks_the_studied_ai_pack_it_changes(paths: HubPaths) -> None:
    packs = paths.agents_dir / "packs"
    ai = _pack(packs, "2026-11-20-rag", "ai-engineer", "Retrieval-augmented generation")
    be = _pack(packs, "2026-11-21-ch", "backend-senior", "Consistent hashing")
    items = [_item("Late chunking beats naive RAG chunks")]
    chat = MatchChat({"updates": [{"item": 1, "concept": 1}]})
    got = news.refresh(paths, _cfg(), packs, chat, "w", NOW, _quiet,
                       collect=lambda *a: items, get=_get)  # fmt: skip
    assert got == [ai.name]
    pack = json.loads((ai / "pack.json").read_text())
    # hidden evidence for the models; nothing the page or notes list
    assert pack["evidence"][0]["url"] == items[0].url and not pack["sources"]
    assert pack["questions"][0]["news"]["status"] == "open"
    assert "news" not in pack["questions"][1]  # no answer, nothing to re-check
    assert "sources" not in json.loads((be / "pack.json").read_text())
    # once a study day; the same item is never attached twice
    assert news.refresh(paths, _cfg(), packs, chat, "w", NOW, _quiet,
                        collect=lambda *a: items, get=_get) == []  # fmt: skip
    assert chat.calls == 1
    assert news.attach(ai, {"url": items[0].url, "title": "t", "date": "d"}, TODAY) == 0


def test_news_needs_corroboration_and_is_off_without_ai_roles(paths: HubPaths) -> None:
    packs = paths.agents_dir / "packs"
    _pack(packs, "2026-11-20-rag", "ai-engineer", "RAG")
    weak = [_item("Hot take on RAG", tier="community", source="medium")]
    chat = MatchChat({"updates": [{"item": 1, "concept": 1}]})
    assert news.refresh(paths, _cfg(), packs, chat, "w", NOW, _quiet,
                        collect=lambda *a: weak, get=_get) == []  # fmt: skip
    off = cfgmod.StudyConfig(priority_roles=[], fresh_days=14)
    assert news.refresh(paths, off, packs, chat, "w", NOW + dt.timedelta(days=1),
                        _quiet, collect=lambda *a: weak, get=_get) == []  # fmt: skip


def test_offline_day_is_tried_again(paths: HubPaths) -> None:
    packs = paths.agents_dir / "packs"
    _pack(packs, "2026-11-20-rag", "ai-engineer", "RAG")
    chat = MatchChat({"updates": []})
    news.refresh(paths, _cfg(), packs, chat, "w", NOW, _quiet,
                 collect=lambda *a: [], get=_get)  # fmt: skip
    assert not news.state_path(paths).exists() and chat.calls == 0


def test_open_news_is_rechecked_right_after_flags_and_settles() -> None:
    q: dict[str, Any] = {
        "answer_md": "a",
        "check": {"status": "verified", "version": 99, "reviewers": ["r"]},
        "news": {"title": "Late chunking", "date": "2026-11-24", "status": "open"},
    }
    assert improve.priority(q, ["r"]) == 1
    assert "Late chunking" in news.claim(q)
    q["check"]["judged"] = False
    assert news.settle(q) == "open" and news.settle(q) == "skipped"
    assert improve.priority(q, ["r"]) is None and news.claim(q) == ""
    q2 = {"check": {"judged": True}, "news": {"status": "open"}}
    assert news.settle(q2) == "applied"


def test_the_model_only_ever_sees_the_laptop_date(paths: HubPaths) -> None:
    """Before the study day starts (``quiet_from``) the study day is still
    yesterday, but the prompt and the date window use the clock's date."""
    packs = paths.agents_dir / "packs"
    _pack(packs, "2026-11-20-rag", "ai-engineer", "RAG")
    early = dt.datetime(2026, 11, 25, 7, 0)
    assert _cfg().study_day(early) == dt.date(2026, 11, 24)
    seen: list[str] = []
    windows: list[dt.date] = []

    def chat(model: str, system: str, user: str, n: int) -> str:
        seen.append(user)
        return json.dumps({"updates": []})

    def collect(*a: Any) -> list[Item]:
        windows.append(a[2])
        return [_item("Something")]

    news.refresh(paths, _cfg(), packs, chat, "w", early, _quiet,
                 collect=collect, get=_get)  # fmt: skip
    assert "Today is 2026-11-25 (this computer's clock)" in seen[0]
    assert "Today is 2026-11-24" not in seen[0] and windows == [dt.date(2026, 11, 25)]
    # the once-a-day gate still follows the study day
    assert json.loads(news.state_path(paths).read_text())["day"] == "2026-11-24"
