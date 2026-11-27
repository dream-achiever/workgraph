# SPDX-License-Identifier: Apache-2.0
"""Foundation -> intermediate -> expert ladder (study/ladder.py)."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import ladder, learn, readiness, runner, srs

D = dt.date(2026, 11, 27)


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv("WORKGRAPH_BROWSER", str(tmp_path / "no-browser"))
    return HubPaths(tmp_path / "hub")


def _pack(paths: HubPaths, name: str, role: str, levels: list[str]) -> None:
    d = runner.packs_dir(paths) / name
    d.mkdir(parents=True)
    qs = [
        {"q": f"Why does {name} step {i} matter?", "level": lv,
         "answer_md": f"A{i}", "tldr": f"T{i}"}
        for i, lv in enumerate(levels, 1)
    ]  # fmt: skip
    (d / "pack.json").write_text(json.dumps({"title": name, "role": role,
                                             "questions": qs}))  # fmt: skip
    data = srs.load(paths)
    srs.add_pack(data, name, len(qs), D)  # due tomorrow: none is a review yet
    srs.save(paths, data)


def _answer(paths: HubPaths, key: str, score: float, day: str) -> None:
    learn.append_log(paths, {"at": f"{day}T10:00:00", "mode": "quiz",
                             "key": key, "score": score})  # fmt: skip


def test_standing_needs_two_pass_days_and_a_slip_reopens() -> None:
    rows = [("lld", "foundation", 8.0, "2026-11-20"),
            ("lld", "foundation", 9.0, "2026-11-20")]  # fmt: skip
    st = ladder.standing(rows)
    assert st["lld"]["tier"] == "foundation"  # same day twice is cramming
    rows.append(("lld", "foundation", 7.0, "2026-11-22"))
    assert ladder.standing(rows)["lld"]["tier"] == "intermediate"
    rows.append(("lld", "foundation", 3.0, "2026-11-25"))
    st = ladder.standing(rows)
    assert st["lld"]["tier"] == "foundation"
    assert "reopened" in ladder.next_step(st["lld"])
    assert ladder.line(st["lld"]) == "foundation 2/2 | intermediate - | expert -"


def test_all_tiers_mastered_stays_expert() -> None:
    rows = [("dsa", t, 8.0, d) for t in ladder.TIERS
            for d in ("2026-11-01", "2026-11-03")]  # fmt: skip
    st = ladder.standing(rows)["dsa"]
    assert st["tier"] == "expert" and st["expert"]["mastered"]
    assert "all three tiers" in ladder.next_step(st)


def test_depth_cap_and_tier_of() -> None:
    assert ladder.capped("advanced", "foundation") == "fundamentals"
    assert ladder.capped("advanced", "intermediate") == "core"
    assert ladder.capped("fundamentals", "expert") == "fundamentals"
    assert ladder.capped("advanced", "") == "advanced"
    assert (
        ladder.tier_of("staff") == "expert" and ladder.tier_of(None) == "intermediate"
    )


def test_order_serves_the_tier_first_and_never_starves() -> None:
    lv = [("s", "staff"), ("b", "basic"), ("i", "intermediate"), ("s2", "senior")]
    qs = [{"q": q, "level": level} for q, level in lv]
    assert [q["q"] for q in ladder.order(qs, "foundation")] == ["b", "i", "s", "s2"]
    assert [q["q"] for q in ladder.order(qs, "expert")][:2] == ["s", "s2"]
    only_expert = [{"q": "x", "level": "staff"}]
    assert ladder.order(only_expert, "foundation") == only_expert


def test_today_and_readiness_follow_the_ladder(paths: HubPaths) -> None:
    name = "2026-11-26-lru-cache"
    _pack(paths, name, "lld", ["senior", "basic", "intermediate"])
    # a new learner: foundation question first, then intermediate
    first = [q["key"] for q in learn.today_items(paths, name, D, 2)]
    assert first == [f"{name}#2", f"{name}#3"]
    # two passing foundation days: the role moves up to intermediate
    _answer(paths, f"{name}#2", 8, "2026-11-24")
    _answer(paths, f"{name}#2", 9, "2026-11-26")
    assert ladder.role_tier(paths, "lld") == "intermediate"
    assert ladder.role_tier(paths, "dsa") == "foundation"  # never answered
    rows = readiness.rows(paths, ["lld"], D)
    assert rows[0]["tier"] == "intermediate"
    assert "ladder at intermediate" in rows[0]["why"]
    rep = {r["role"]: r for r in ladder.report(paths, ["dsa"])}
    assert rep["dsa"]["tier"] == "foundation" and rep["lld"]["tier"] == "intermediate"


def test_deck_answers_never_count(paths: HubPaths) -> None:
    _answer(paths, "deck:history-reads#1", 9, "2026-11-24")
    _answer(paths, "deck:history-reads#1", 9, "2026-11-26")
    assert ladder.load(paths) == {}


def test_config_ladder_roundtrip(paths: HubPaths) -> None:
    cfg = cfgmod.load(paths)
    assert cfg.ladder is True
    cfg.ladder = False
    cfgmod.save(paths, cfg)
    assert cfgmod.load(paths).ladder is False


def test_outline_caps_depth_at_the_tier() -> None:
    from workgraph.agents.study import curriculum
    from workgraph.agents.study import generate as gen

    role = curriculum.Role("lld", "LLD", "design", ("LRU cache",))
    pick = curriculum.Pick(role, "Consistent hashing at scale", "curriculum",
                           tier="foundation")  # fmt: skip
    reply = {
        "title": "Consistent hashing", "depth": "advanced", "visuals": [],
        "questions": [
            {"q": "Why does adding a node move only some keys?", "level": "basic"},
            {"q": "How do virtual nodes even out load across servers?",
             "level": "intermediate"},
            {"q": "Walk through what happens to keys when a node leaves.",
             "level": "intermediate"},
        ],
    }  # fmt: skip

    def chat(
        model: str, system: str, user: str, n: int, *a: object, **k: object
    ) -> str:
        return json.dumps(reply)

    data = gen.outline(chat, "w", pick, 3)
    assert data["depth"] == "fundamentals" and data["tier"] == "foundation"


def test_runner_writes_the_pack_at_the_role_tier(paths: HubPaths) -> None:
    """End to end through runner.generate with the fake model: a new
    learner's pack is capped at foundation; with the ladder off it is not."""
    from test_agents_study import FakeChat

    from workgraph.agents.study import models

    evening = dt.datetime(2026, 11, 27, 20, 0)
    roles = models.Roles("big", "small", "")
    cfg = cfgmod.StudyConfig(roles=["backend-senior"], questions=3)
    logs: list[str] = []
    got = runner.generate(paths, cfg, roles, FakeChat(), None, evening, logs.append)
    pack = json.loads((got.pack_dir / "pack.json").read_text())
    assert pack["tier"] == "foundation" and pack["depth"] == "fundamentals"
    assert any("ladder: backend-senior is at foundation" in x for x in logs)
    off = cfgmod.StudyConfig(roles=["backend-senior"], questions=3, ladder=False)
    nxt = runner.generate(paths, off, roles, FakeChat(), None,
                          evening + dt.timedelta(days=1), logs.append)  # fmt: skip
    uncapped = json.loads((nxt.pack_dir / "pack.json").read_text())
    assert "tier" not in uncapped and uncapped["depth"] != "fundamentals"
