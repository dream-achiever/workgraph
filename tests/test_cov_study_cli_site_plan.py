# SPDX-License-Identifier: Apache-2.0
"""``study site grid|route|sources|eval|weekly|dedup`` and the goal-tree
builder (ADR-0077 §39.4). The goals, the grid, routes, sources, the gold set
and the weekly report are faked; nothing is crawled and no model runs."""

from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import cli_site_plan as csp
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import (
    siteindex_frontier,
    siteindex_goaltree,
    siteindex_gold,
    siteindex_grid,
    siteindex_route,
    siteindex_semantic,
    siteindex_sources,
    siteindex_weekly,
    siteindex_xdup,
)


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _args(*argv: str) -> argparse.Namespace:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="site_command")
    csp.add_parser(sub)
    return p.parse_args(list(argv))


GOAL = SimpleNamespace(name="inference", weight=2.0)


def _goals(monkeypatch: pytest.MonkeyPatch, goals: list[Any]) -> None:
    monkeypatch.setattr(siteindex_frontier, "for_run", lambda p, c: goals)


def _grid() -> dict[str, Any]:
    return {
        "goals": [
            {
                "goal": "inference",
                "weight": 2.0,
                "complete_topics": 1,
                "of": 3,
                "completeness": 0.5,
                "targets": {"explain": 2, "practice": 1},
                "practice_from": "katas",
                "next_kata": "kv-cache",
                "topics": [
                    {
                        "topic": "batching",
                        "complete": True,
                        "roles": {"explain": 2},
                        "best": None,
                        "missing": [],
                    },
                    {
                        "topic": "kv cache",
                        "complete": False,
                        "roles": {"explain": 1},
                        "best": {"title": "KV cache explained", "url": "https://k"},
                        "pooled": 2,
                        "mentions": 1,
                        "missing": ["practice"],
                    },
                    {
                        "topic": "quant",
                        "complete": False,
                        "roles": {},
                        "best": None,
                        "mentions": 3,
                        "missing": ["explain"],
                    },
                ],
            }
        ]
    }


# ------------------------------------------------------------------ grid
def test_grid_no_goal(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    _goals(monkeypatch, [GOAL])
    assert csp.run(_args("grid", "--goal", "zzz"), paths, cfgmod.StudyConfig()) == 1
    assert "no goal to measure" in capsys.readouterr().out


def test_grid_text_json_and_hint(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    _goals(monkeypatch, [GOAL])
    monkeypatch.setattr(siteindex_grid, "build", lambda p, g: _grid())
    monkeypatch.setattr(siteindex_sources, "gap_packs", lambda p, g: [{"x": 1}])
    monkeypatch.setattr(siteindex_sources, "hint", lambda packs: "TIP: add packs")
    cfg = cfgmod.StudyConfig()
    assert csp.run(_args("grid"), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "## inference (weight 2.0): 1/3 topics complete, 50% of targets" in out
    assert "batching" not in out
    assert "- kv cache" in out and "+ 2 shared (katas)" in out
    assert "only named on 1 list page" in out and "e.g. KV cache explained" in out
    assert "named on 3 list pages" in out
    assert "career kata start kv-cache" in out and "TIP: add packs" in out
    assert csp.run(_args("grid", "--all"), paths, cfg) == 0
    assert "+ batching" in capsys.readouterr().out
    monkeypatch.setattr(siteindex_sources, "hint", lambda packs: "")
    assert csp.run(_args("grid", "--json"), paths, cfg) == 0
    assert json.loads(capsys.readouterr().out)["goals"][0]["goal"] == "inference"


# ------------------------------------------------------------------ route
def test_route_paths(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    cfg = cfgmod.StudyConfig()
    _goals(monkeypatch, [])
    assert csp.run(_args("route"), paths, cfg) == 1
    assert "no goal:" in capsys.readouterr().out
    _goals(monkeypatch, [GOAL])
    monkeypatch.setattr(siteindex_grid, "build", lambda p, g: {})
    monkeypatch.setattr(siteindex_grid, "gaps", lambda grid: {"kv": 0.5})
    monkeypatch.setattr(siteindex_route, "next_steps", lambda p, g, n, gaps: [])
    assert csp.run(_args("route"), paths, cfg) == 0
    assert "no relevant pages indexed yet" in capsys.readouterr().out
    step = {
        "goal": "inference",
        "topic": "kv",
        "step": "read",
        "level": "intro",
        "title": "KV",
        "url": "https://k",
    }
    got: list[Any] = []
    monkeypatch.setattr(
        siteindex_route,
        "next_steps",
        lambda p, g, n, gaps: got.append((n, gaps)) or [step],
    )
    assert csp.run(_args("route", "-n", "4"), paths, cfg) == 0
    out = capsys.readouterr().out
    assert " 1. [inference] kv: read (intro)" in out and "site done URL" in out
    assert got[0] == (4, {"kv": 0.5})
    assert csp.run(_args("route", "--json"), paths, cfg) == 0
    assert json.loads(capsys.readouterr().out) == [step]


# ------------------------------------------------------------------ sources
def test_sources_decisions_and_listing(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    calls: list[Any] = []
    monkeypatch.setattr(
        siteindex_sources,
        "decide",
        lambda p, h, s: calls.append(("decide", h, s)) or h != "ghost.dev",
    )
    monkeypatch.setattr(
        siteindex_sources,
        "set_daily",
        lambda p, h, on=True: ["a.dev"] if on else [],
    )
    monkeypatch.setattr(
        siteindex_sources,
        "add_pack",
        lambda p, n, remove=False: [] if remove else ["sre"],
    )
    monkeypatch.setattr(
        siteindex_sources,
        "load",
        lambda p: {
            "packs": [],
            "discovered": {
                "x.dev": {
                    "status": "suggested",
                    "value": 2,
                    "sites": 3,
                    "pages": 4,
                    "anchors": ["raft", "paxos"],
                },
                "y.dev": {"status": "approved", "value": 5},
                "z.dev": {"status": "rejected"},
            },
        },
    )
    monkeypatch.setattr(
        siteindex_sources,
        "skipped_pack_sites",
        lambda p: [{"host": "s.dev", "packs": ["sre"], "seeds": []}],
    )
    args = _args(
        "sources",
        "--approve",
        "a.dev",
        "--daily",
        "a.dev",
        "--not-daily",
        "a.dev",
        "--reject",
        "b.dev",
        "--reject",
        "ghost.dev",
        "--pack",
        "sre",
        "--drop-pack",
        "sre",
    )
    assert csp.run(args, paths, cfgmod.StudyConfig()) == 0
    out = capsys.readouterr().out
    assert "a.dev: approved (indexed from the next run)" in out
    assert "daily sites: a.dev" in out and "daily sites: -" in out
    assert "b.dev: rejected" in out and "ghost.dev: unknown" in out
    assert "packs in use: sre" in out and "packs in use: -" in out
    assert "seed packs in use: -" in out and "seed packs: " in out
    assert "pack site you skipped: s.dev (sre; whole site)" in out
    assert "\nsuggested:" in out and "cited by 3 sites, 4 pages  raft; paxos" in out
    assert "\napproved:" in out and "\nrejected:" in out
    assert ("decide", "a.dev", "approved") in calls


def test_sources_gaps_scan_json(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    _goals(monkeypatch, [GOAL])
    monkeypatch.setattr(siteindex_grid, "build", lambda p, g: {})
    added: list[str] = []
    monkeypatch.setattr(
        siteindex_sources, "add_pack", lambda p, n, remove=False: added.append(n)
    )
    monkeypatch.setattr(
        siteindex_sources,
        "gap_packs",
        lambda p, g: [{"pack": "llm", "goal": "inference", "completeness": 0.25}],
    )
    monkeypatch.setattr(siteindex_sources, "discover", lambda p, g: ["a", "b"])
    data = {"packs": ["llm"], "discovered": {}}
    monkeypatch.setattr(siteindex_sources, "load", lambda p: data)
    args = _args("sources", "--gaps", "--scan", "--json")
    assert csp.run(args, paths, cfgmod.StudyConfig()) == 0
    out = capsys.readouterr().out
    assert "pack llm: added (inference 25%)" in out and added == ["llm"]
    assert "2 sources suggested" in out
    assert json.loads(out[out.index("{") :]) == data
    monkeypatch.setattr(siteindex_sources, "gap_packs", lambda p, g: [])
    assert (
        csp.run(_args("sources", "--gaps", "--json"), paths, cfgmod.StudyConfig()) == 0
    )
    assert "no thin track without its seed pack" in capsys.readouterr().out


# ------------------------------------------------------------------ eval
def _res(labels: int) -> dict[str, Any]:
    return {
        "labels": labels,
        "precision": 0.8,
        "recall": 0.5,
        "tp": 4,
        "fp": 1,
        "fn": 4,
        "tn": 3,
        "unread": 2,
        "wrong": [{"url": "https://w", "mark": "useful", "score": 0.1}],
    }


def test_eval_no_labels_text_and_json(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    _goals(monkeypatch, [GOAL])
    recorded: list[Any] = []
    monkeypatch.setattr(siteindex_gold, "record", lambda p, r: recorded.append(r))
    monkeypatch.setattr(siteindex_gold, "history", lambda p: [])
    monkeypatch.setattr(siteindex_gold, "regressed", lambda r, prev: [])
    monkeypatch.setattr(siteindex_gold, "evaluate", lambda p, g, s: _res(0))
    cfg = cfgmod.StudyConfig()
    assert csp.run(_args("eval"), paths, cfg) == 0
    assert "no marked pages" in capsys.readouterr().out and recorded == []
    monkeypatch.setattr(siteindex_gold, "evaluate", lambda p, g, s: _res(9))
    assert csp.run(_args("eval", "--json"), paths, cfg) == 0
    assert json.loads(capsys.readouterr().out)["regressed"] == []
    assert len(recorded) == 1


def test_eval_regression_fails(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    _goals(monkeypatch, [GOAL])
    sems: list[Any] = []
    monkeypatch.setattr(siteindex_gold, "record", lambda p, r: None)
    monkeypatch.setattr(siteindex_gold, "history", lambda p: [{"precision": 0.9}])
    monkeypatch.setattr(
        siteindex_gold,
        "regressed",
        lambda r, prev: [f"precision < {prev['precision']}"],
    )
    monkeypatch.setattr(
        siteindex_gold, "evaluate", lambda p, g, s: sems.append(s) or _res(9)
    )
    monkeypatch.setattr(
        siteindex_semantic.Semantic, "last", classmethod(lambda cls, p: "SEM")
    )
    cfg = cfgmod.StudyConfig(site_goal_semantic=True)
    assert csp.run(_args("eval"), paths, cfg) == 1
    out = capsys.readouterr().out
    assert "9 marked pages: precision 0.8, recall 0.5" in out
    assert "wrong: https://w marked useful, scored 0.1" in out
    assert "WORSE than last check: precision < 0.9" in out
    assert sems == ["SEM"]


# ------------------------------------------------------------------ weekly/dedup
def test_weekly_and_dedup(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    cfg = cfgmod.StudyConfig()
    _goals(monkeypatch, [])
    assert csp.run(_args("weekly"), paths, cfg) == 1
    capsys.readouterr()
    _goals(monkeypatch, [GOAL])
    monkeypatch.setattr(siteindex_gold, "evaluate", lambda p, g, s: _res(0))
    monkeypatch.setattr(siteindex_weekly, "build", lambda p, g, day, ev: "# Week")
    monkeypatch.setattr(siteindex_weekly, "write", lambda p, text: Path("/w.md"))
    assert csp.run(_args("weekly"), paths, cfg) == 0
    assert capsys.readouterr().out == "# Week\nwritten: /w.md\n"
    monkeypatch.setattr(siteindex_xdup, "mark", lambda p: {"marked": 5})
    assert csp.run(_args("dedup"), paths, cfg) == 0
    assert "5 pages are copies" in capsys.readouterr().out


# ------------------------------------------------------------------ goal tree
def _goal_args(**kw: Any) -> argparse.Namespace:
    p = argparse.ArgumentParser()
    csp.add_goal_args(p)
    ns = p.parse_args([])
    ns.text, ns.level = "", "senior"
    for k, v in kw.items():
        setattr(ns, k, v)
    return ns


def _tree(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    saved: list[Any] = []
    monkeypatch.setattr(
        siteindex_goaltree, "parse_track", lambda t: {"preset": t, "weight": 1.0}
    )
    monkeypatch.setattr(
        siteindex_goaltree, "from_jd", lambda jd: [{"preset": "jd-track"}]
    )
    monkeypatch.setattr(
        siteindex_goaltree,
        "tracks_from_text",
        lambda text: [{"preset": "llm"}, {"preset": "sre"}],
    )
    monkeypatch.setattr(siteindex_goaltree, "left_out", lambda text: ["llm", "gpu"])
    monkeypatch.setattr(siteindex_goaltree, "unmatched", lambda text: ["cobol"])

    def save(p: Any, name: str, text: str, tracks: list[Any], level: str) -> Any:
        saved.append((name, text, [t["preset"] for t in tracks], level))
        return [
            SimpleNamespace(
                name=f"{name}/{t['preset']}",
                weight=1.0 + i,
                topics=["a"],
                targets={"explain": 2},
                half_life=30 if i else 0,
            )
            for i, t in enumerate(tracks)
        ]

    monkeypatch.setattr(siteindex_goaltree, "save", save)
    return saved


def test_build_tree_semantic_only(paths: HubPaths, capsys: Any) -> None:
    cfg = cfgmod.StudyConfig()
    assert csp.build_tree(_goal_args(semantic="on"), paths, cfg, "g") is False
    assert cfg.site_goal_semantic is True
    assert cfgmod.load(paths).site_goal_semantic is True
    assert "semantic scoring: on" in capsys.readouterr().out


def test_build_tree_from_text_and_jd(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: Any, tmp_path: Path
) -> None:
    saved = _tree(monkeypatch)
    jd = tmp_path / "jd.txt"
    jd.write_text("We need   an inference engineer")
    cfg = cfgmod.StudyConfig(site_goal_crawl="off")
    args = _goal_args(tree=True, track=["sre"], from_jd=str(jd))
    assert csp.build_tree(args, paths, cfg, "goal") is True
    name, text, presets, level = saved[0]
    assert name == "goal"
    assert text == "job description: We need an inference engineer"
    assert presets == ["jd-track", "llm", "sre"] and level == "senior"
    out = capsys.readouterr().out
    assert "left out (more than 18 areas" in out and "gpu" in out
    assert "matches no track (not crawled for): cobol" in out
    assert "goal tree goal: 3 tracks" in out and "ages over 30 days" in out
    assert out.index("goal/sre") < out.index("goal/jd-track")  # by weight
    assert "the goal crawl is off" in out


def test_build_tree_tracks_only_from_stdin(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    saved = _tree(monkeypatch)
    monkeypatch.setattr("sys.stdin", io.StringIO("posting text"))
    args = _goal_args(track=["k8s"], from_jd="-")
    args.text = "my own goal"
    assert csp.build_tree(args, paths, cfgmod.StudyConfig(), "g2") is True
    assert saved[0][1] == "my own goal" and saved[0][2] == ["k8s", "jd-track"]
    out = capsys.readouterr().out
    assert "left out" not in out and "goal crawl is off" not in out
