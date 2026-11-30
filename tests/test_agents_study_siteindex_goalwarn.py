# SPDX-License-Identifier: Apache-2.0
"""The design case-study preset and the "no goals" warning of the website
index (ADR-0077 §39.4): ``status`` and the daily brief say when the index
crawls by its fixed word list because no goal is set or the goal crawl is off."""

from __future__ import annotations

from typing import Any

from test_agents_study_siteindex_goal import _cli, _paths
from workgraph.agents.brief import facts
from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_goal as gm
from workgraph.agents.study import siteindex_goaltree as tree
from workgraph.agents.study import siteindex_presets as presets
from workgraph.agents.study import siteindex_score as score
from workgraph.agents.study import siteindex_seedpacks as packs
from workgraph.agents.study import siteindex_store as store


def _indexed(paths: HubPaths, host: str = "learn.dev") -> None:
    with store.connect(paths, host):
        pass


# -- system-design-cases preset ---------------------------------------------


def test_case_study_preset_is_named_by_text_and_groups() -> None:
    assert "system-design-cases" in gm.PRESETS
    assert presets.meta("system-design-cases")["targets"] == {
        "read": 1,
        "practice": 1,
    }
    assert "system-design-cases" in gm.presets_in("HLD case studies")
    assert "system-design-cases" in gm.presets_in("system design case study")
    names = {t["preset"] for t in tree.tracks_from_text("interview preparation")}
    assert "system-design-cases" in names
    assert packs.PACKS["system-design-cases"]


def test_case_study_preset_scores_case_pages_not_concept_pages() -> None:
    g = gm.from_text("cases", "", preset="system-design-cases")
    case, _ = score.field_score(g, "Design a URL Shortener: system design interview")
    lld, _ = score.field_score(g, "Low level design of a parking lot")
    concept, _ = score.field_score(g, "System design basics: what is a system")
    assert case > 0 and lld > 0
    assert concept == 0.0  # "system" + "design" alone match no case topic
    # a product or game name alone is not a design problem (seen live)
    for title in (
        "New whatsapp group for Competitive Programming",
        "How to download m3u8 and ts video movie streams",
    ):
        assert score.field_score(g, title)[0] == 0.0, title
    assert score.field_score(g, "Snakes and Ladders LLD")[1] == ["snak ladder"]


# -- warning ----------------------------------------------------------------


def test_no_warning_before_any_site_is_indexed(tmp_path: Any) -> None:
    paths = _paths(tmp_path)
    assert gm.warning(paths) == ""


def test_warning_when_sites_are_indexed_without_goals(tmp_path: Any) -> None:
    paths = _paths(tmp_path)
    _indexed(paths)
    assert "no goals set" in gm.warning(paths)
    assert "site_goal_crawl = off" in gm.warning(paths, "off")
    tree.save(paths, "prep", "system design", [{"preset": "system-design"}])
    assert gm.warning(paths) == ""
    assert "site_goal_crawl = off" in gm.warning(paths, "off")  # goals, but off


def test_status_and_brief_show_the_warning(tmp_path: Any, capsys: Any) -> None:
    paths = _paths(tmp_path)
    _indexed(paths)
    assert "no goals set" in _cli(["site", "status"], paths, capsys)
    items = facts._site_goal_items(paths)
    assert len(items) == 1 and items[0].command == gm.SET_GOAL
    assert gm.SET_GOAL not in items[0].text  # command shown once, not twice
    tree.save(paths, "prep", "system design", [{"preset": "system-design"}])
    assert facts._site_goal_items(paths) == []
    assert "goals: prep/system-design" in _cli(["site", "status"], paths, capsys)
    cfg = paths.home / ".agents" / "study" / "config.json"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text('{"site_goal_crawl": "off"}', encoding="utf-8")
    off = facts._site_goal_items(paths)
    assert len(off) == 1 and off[0].command == gm.MODE_ON
