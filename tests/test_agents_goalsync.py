# SPDX-License-Identifier: Apache-2.0
"""Goal sync: study, job leads and the site goal follow the goal file."""

from __future__ import annotations

from pathlib import Path

import pytest

from workgraph.agents import HubPaths, goalsync
from workgraph.agents.career.leads import config as lcfg
from workgraph.agents.study import config as scfg
from workgraph.agents.study import siteindex_goal as gm

GOAL = """---
name: goal
---
**Goal (v4):** offers from remote product and AI companies.

- **Main: Senior Forward Deployed Engineer (FDE).**
- **Backup: Senior Backend / Distributed Systems Engineer moving into AI platform and \
agentic systems.**
- **Jobs also: Senior Inference Engineer** (boosted like FDE)
- Stretch (later, not priority): Principal SDE

Areas: system design, LLD, DSA, agentic AI.

**Why:** Kafka and Go are only mentioned here.
**Version log**
- v1: Main: Senior Data Scientist
"""


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _set(paths: HubPaths, text: str = GOAL) -> Path:
    f = paths.agents_dir / "my-goal.md"
    f.write_text(text, encoding="utf-8")
    goalsync.save_state(paths, {"file": str(f), "site_goal": "offer"})
    return f


def test_parse_tiers_version_and_notes_left_out() -> None:
    p = goalsync.parse(GOAL)
    assert p.version == "v4"
    assert p.tiers["main"] == ["forward-deployed"]
    assert p.tiers["backup"] == ["backend-senior", "ai-engineer", "agentic-engineering"]
    assert p.tiers["also"] == ["inference-engineer"]
    assert p.priority == [
        "forward-deployed",
        "backend-senior",
        "ai-engineer",
        "agentic-engineering",
    ]
    assert "principal-engineer" in p.rotation and "principal-engineer" not in p.priority
    assert "inference" in p.boosts and "forward deployed" in p.boosts
    assert "Kafka" not in p.text and "Data Scientist" not in p.text


def test_unlabelled_goal_counts_every_named_role_as_main() -> None:
    p = goalsync.parse("I want an AI platform or inference job.")
    assert p.tiers == {"main": ["ai-engineer", "inference-engineer"]}


def test_no_goal_file_changes_nothing(paths: HubPaths) -> None:
    assert goalsync.sync(paths) is None
    assert (
        not scfg.config_path(paths).exists() if hasattr(scfg, "config_path") else True
    )


def test_sync_aligns_study_leads_and_site_and_keeps_manual(paths: HubPaths) -> None:
    cfg = scfg.load(paths)
    cfg.roles = [*cfg.roles, "dsa"] if "dsa" not in cfg.roles else cfg.roles
    cfg.priority_roles = ["dsa"]
    scfg.save(paths, cfg)
    lc = lcfg.load(paths)
    lc.include = ["rust"]
    lcfg.save(paths, lc)
    _set(paths)

    done = goalsync.sync(paths)
    assert done and len(done) == 3
    cfg = scfg.load(paths)
    assert cfg.roles[0] == "forward-deployed"
    assert cfg.priority_roles[:4] == [
        "forward-deployed",
        "backend-senior",
        "ai-engineer",
        "agentic-engineering",
    ]
    assert "dsa" in cfg.priority_roles  # kept: added by hand
    assert (
        "inference-engineer" in cfg.roles
        and "inference-engineer" not in cfg.priority_roles
    )
    inc = lcfg.load(paths).include
    assert inc[0] == "rust" and "inference" in inc
    row = next(
        r for r in gm._read(gm.goals_path(paths))["goals"] if r["name"] == "offer"
    )
    assert {"fde", "system-design", "dsa"} <= {t["preset"] for t in row["tracks"]}

    assert goalsync.sync(paths) is None  # unchanged file: no work


def test_changed_file_resyncs_and_dry_run_writes_nothing(paths: HubPaths) -> None:
    f = _set(paths)
    goalsync.sync(paths)
    f.write_text(
        GOAL.replace("Jobs also: Senior Inference Engineer", "Jobs also: Applied AI"),
        "utf-8",
    )
    before = scfg.config_path(paths).read_text() if hasattr(scfg, "config_path") else ""
    assert goalsync.sync(paths, dry=True) is not None
    if before:
        assert scfg.config_path(paths).read_text() == before
    assert goalsync.load_state(paths)["synced"] != goalsync.parse(f.read_text()).digest
    goalsync.sync(paths)
    assert goalsync.load_state(paths)["synced"] == goalsync.parse(f.read_text()).digest


def _offer_row(paths: HubPaths) -> dict:
    return next(
        r for r in gm._read(gm.goals_path(paths))["goals"] if r["name"] == "offer"
    )


def test_a_preset_change_in_the_code_reaches_the_stored_plan_once(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2026-12-26: the career preset went 0.4 -> 0.6, but the stored plan kept
    0.4: sync skipped an unchanged goal file, and even --force skipped the
    site plan while its text was the same."""
    from workgraph.agents.study.siteindex import goaltree

    _set(paths)
    goalsync.sync(paths)
    real = goaltree.tracks_from_text

    def heavier(text: str) -> list:
        return [{**t, "weight": 0.95} for t in real(text)]

    monkeypatch.setattr(goaltree, "tracks_from_text", heavier)
    done = goalsync.sync(paths)  # goal file unchanged
    assert done and any(d.startswith("site goal offer") for d in done)
    assert {t["weight"] for t in _offer_row(paths)["tracks"]} == {0.95}
    assert goalsync.sync(paths) is None  # applied once, not on every command


def test_hand_tuned_tracks_stay_while_code_and_goal_are_unchanged(
    paths: HubPaths,
) -> None:
    _set(paths)
    goalsync.sync(paths)
    data = gm._read(gm.goals_path(paths))
    row = next(r for r in data["goals"] if r["name"] == "offer")
    row["tracks"][0]["weight"] = 0.11  # `site goal offer --track x:0.11`
    gm._write(gm.goals_path(paths), data)
    assert goalsync.sync(paths) is None
    assert _offer_row(paths)["tracks"][0]["weight"] == 0.11


def test_state_from_before_site_tracks_is_not_stale(paths: HubPaths) -> None:
    _set(paths)
    goalsync.sync(paths)
    state = goalsync.load_state(paths)
    state.pop("site_tracks")  # a goal.json written by an older release
    goalsync.save_state(paths, state)
    assert goalsync.sync(paths) is None  # stored plan already matches the code


def test_ensure_never_raises(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    _set(paths)
    (paths.agents_dir / "study").mkdir(exist_ok=True)
    (paths.agents_dir / "study" / "config.json").write_text("{not json", "utf-8")
    goalsync.ensure(paths)
    assert "goal sync skipped" in capsys.readouterr().err
