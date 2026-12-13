# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents goal file|sync|status`` CLI, ``ensure`` and the
no-change paths of the study/leads/site appliers. The hub lives in tmp_path;
nothing is crawled and no model runs."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths, goalsync
from workgraph.agents.career.leads import config as lcfg
from workgraph.agents.study import config as scfg

GOAL = """---
name: goal
---
**Goal (v4):** offers from remote product and AI companies.

- **Main: Senior Forward Deployed Engineer (FDE).**
- **Backup: Senior Backend / Distributed Systems Engineer.**
- **Jobs also: Senior Inference Engineer** (boosted like FDE)
- Stretch (later, not priority): Principal SDE

Areas: system design, LLD, DSA, agentic AI.
"""


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _goal_file(paths: HubPaths, text: str = GOAL) -> Path:
    f = paths.agents_dir / "goal.md"
    f.write_text(text, encoding="utf-8")
    return f


def _run(paths: HubPaths, *argv: str) -> int:
    p = argparse.ArgumentParser()
    goalsync.add_goal_parser(p.add_subparsers(dest="c"))
    return goalsync.cmd_goal(p.parse_args(["goal", *argv]), paths)


def test_status_without_file(paths: HubPaths, capsys: Any) -> None:
    assert goalsync.cmd_goal(argparse.Namespace(), paths) == 0
    assert "no goal file set" in capsys.readouterr().out


def test_file_missing_path(paths: HubPaths, capsys: Any) -> None:
    assert _run(paths, "file", str(paths.home / "nope.md")) == 2
    assert "no such file" in capsys.readouterr().err


def test_file_sync_then_status(paths: HubPaths, capsys: Any) -> None:
    f = _goal_file(paths)
    assert _run(paths, "file", str(f), "--site-goal", "offer") == 0
    out = capsys.readouterr().out
    assert f"goal file: {f.resolve()}" in out and "aligned: " in out
    state = goalsync.load_state(paths)
    assert state["site_goal"] == "offer" and state["synced"]
    assert "study priority" in "; ".join(state["applied"])
    assert _run(paths, "sync") == 0
    assert "nothing to do" in capsys.readouterr().out
    assert _run(paths, "sync", "--force", "--dry-run") == 0
    assert "would change: already in step" in capsys.readouterr().out
    assert _run(paths, "status") == 0
    out = capsys.readouterr().out
    assert "version: v4; changed since sync: False" in out
    assert "site goal: offer" in out and "last sync: 20" in out
    f.write_text(GOAL.replace("v4", "v5"))
    assert _run(paths, "status") == 0
    assert "changed since sync: True" in capsys.readouterr().out
    f.unlink()
    assert _run(paths, "status") == 0
    assert "(missing)" in capsys.readouterr().out
    assert goalsync.sync(paths) is None


def test_dry_run_changes_nothing(paths: HubPaths, capsys: Any) -> None:
    f = _goal_file(paths)
    goalsync.save_state(paths, {"file": str(f)})
    before = scfg.load(paths).roles
    assert _run(paths, "sync", "--dry-run") == 0
    assert "would change: " in capsys.readouterr().out
    assert scfg.load(paths).roles == before
    assert "synced" not in goalsync.load_state(paths)


def test_appliers_skip_when_nothing_matches(paths: HubPaths) -> None:
    p = goalsync.parse("no roles named here at all")
    assert goalsync._study(paths, p, False) == ""
    assert goalsync._site(paths, p, "goal", False) == ""
    cfg = lcfg.load(paths)
    cfg.include = [*cfg.include, *goalsync.parse(GOAL).boosts]
    lcfg.save(paths, cfg)
    assert goalsync._leads(paths, goalsync.parse(GOAL), False) == ""


def test_site_unchanged_is_left_alone(paths: HubPaths) -> None:
    p = goalsync.parse(GOAL)
    first = goalsync._site(paths, p, "goal", False)
    assert first.startswith("site goal goal: ")
    assert goalsync._site(paths, p, "goal", False) == ""


def test_ensure_reports_and_survives_errors(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setattr(goalsync, "sync", lambda p: ["study x", "leads y"])
    goalsync.ensure(paths)
    assert "goal changed, aligned: study x; leads y" in capsys.readouterr().err

    def boom(p: Any) -> Any:
        raise RuntimeError("bad yaml")

    monkeypatch.setattr(goalsync, "sync", boom)
    goalsync.ensure(paths)
    assert "goal sync skipped: bad yaml" in capsys.readouterr().err
    monkeypatch.setattr(goalsync, "sync", lambda p: None)
    goalsync.ensure(paths)
    assert capsys.readouterr().err == ""
