# SPDX-License-Identifier: Apache-2.0
"""``agents plan check`` (plan v4 E17, ADR-0073)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]

from workgraph.agents.context import HubPaths
from workgraph.agents.plan.cli import cmd_plan, run
from workgraph.agents.plan.evidence import run_check
from workgraph.agents.plan.status_block import BEGIN, END, render, replace_block
from workgraph.agents.plan.tracker import freeze_blockers, tracker_ids, validate

REPO = Path(__file__).resolve().parents[1]
TODAY = dt.date(2026, 11, 19)


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "src" / "feature.py").write_text("def shipped():\n    return 1\n")
    (root / "plan").mkdir()
    _git(root, "init", "-q")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "add", ".")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")
    return root


def _tracker(root: Path, items: list[dict[str, Any]], **top: Any) -> Path:
    data = {
        "plan": "Test plan",
        "version": "v1",
        "state": "open",
        **top,
        "items": items,
    }
    path = root / "plan" / "tracker.yaml"
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    (root / "plan" / "README.md").write_text(f"# Plan\n\n{BEGIN}\n{END}\n\nTail.\n")
    return path


def _item(iid: str, status: str, evidence: list[Any], **kw: Any) -> dict[str, Any]:
    return {
        "id": iid,
        "title": f"Item {iid}",
        "status": status,
        "owner": "agent",
        "evidence": evidence,
        **kw,
    }


# ---- evidence kinds ----
def test_evidence_kinds(repo: Path) -> None:
    head = _git(repo, "rev-parse", "HEAD")
    assert run_check({"path": "src/feature.py"}, repo)[0] == "pass"
    assert run_check({"path": "src/missing.py"}, repo)[0] == "fail"
    assert run_check({"path": "~/no/such/hub/file"}, repo)[0] == "unverifiable"
    grep = {"grep": {"path": "src/feature.py", "pattern": r"^def shipped"}}
    assert run_check(grep, repo)[0] == "pass"
    no_grep = {"no_grep": {"path": "src/feature.py", "pattern": "TODO"}}
    assert run_check(no_grep, repo)[0] == "pass"
    assert (
        run_check({"no_grep": {"path": "src/gone.py", "pattern": "x"}}, repo)[0]
        == "pass"
    )
    assert run_check({"glob_min": {"pattern": "src/*.py", "min": 1}}, repo)[0] == "pass"
    assert run_check({"glob_min": {"pattern": "src/*.py", "min": 2}}, repo)[0] == "fail"
    assert run_check({"git_ancestor": head}, repo)[0] == "pass"
    assert run_check({"git_ancestor": "0" * 40}, repo)[0] == "unverifiable"
    assert run_check({"test": "true"}, repo)[0] == "skipped"
    assert run_check({"test": "true"}, repo, tests=True)[0] == "pass"
    assert run_check({"test": "false"}, repo, tests=True)[0] == "fail"
    assert run_check({"nope": 1}, repo)[0] == "fail"
    assert run_check({"path": "a", "grep": "b"}, repo)[0] == "fail"


# ---- both directions ----
def test_done_failing_and_open_passing_both_fail(repo: Path) -> None:
    tracker = _tracker(
        repo,
        [
            _item("A1", "done", [{"path": "src/feature.py"}], adr="ADR-1"),
            _item("A2", "done", [{"path": "src/missing.py"}]),
            _item("A3", "planned", [{"path": "src/feature.py"}]),
            _item("A4", "planned", [{"path": "src/later.py"}]),
        ],
    )
    res = validate(tracker, today=TODAY)
    assert any(e.startswith("A2: marked done but evidence fails") for e in res.errors)
    assert res.stale == ["A3"]
    assert not any(e.startswith(("A1", "A4")) for e in res.errors)


def test_manual_evidence_expires(repo: Path) -> None:
    items = [
        {
            "id": "M1",
            "title": "t",
            "status": "done",
            "owner": "dev",
            "manual_evidence": "checked by hand",
            "verified": "2026-09-01",
        },
        {"id": "M2", "title": "t", "status": "done", "owner": "dev"},
    ]
    tracker = _tracker(repo, items, max_age_days=30)
    res = validate(tracker, today=TODAY)
    assert any(
        "M1: manual evidence last verified 79 days ago" in w for w in res.warnings
    )
    assert any(e.startswith("M2: no evidence checks") for e in res.errors)
    strict = validate(tracker, today=TODAY, strict=True)
    assert any(e.startswith("M1: manual evidence") for e in strict.errors)


def test_malformed_items(repo: Path) -> None:
    items = [
        {
            "id": "X1",
            "title": "t",
            "status": "blocked",
            "owner": "a",
            "evidence": [{"path": "src/later.py"}],
        },
        {"id": "X1", "title": "t", "status": "dropped", "owner": "a"},
        {"id": "X3", "title": "t", "status": "carried", "owner": "a", "reason": "r"},
        {
            "id": "X4",
            "title": "t",
            "status": "shipped",
            "owner": "a",
            "evidence": [{"path": "src/later.py"}],
        },
        {"id": "X5", "status": "planned", "evidence": [{"path": "src/later.py"}]},
    ]
    errors = validate(_tracker(repo, items), today=TODAY).errors
    for expected in (
        "X1: blocked needs blocked_by",
        "X1: duplicate id",
        "X1: dropped needs reason",
        "X3: carried needs carried_to",
        "X4: status 'shipped'",
        "X5: missing title",
        "X5: missing owner",
    ):
        assert any(e.startswith(expected) for e in errors), expected


def test_unverifiable_is_reported_not_failed(repo: Path) -> None:
    tracker = _tracker(repo, [_item("H1", "done", [{"path": "~/no/such/hub/skill"}])])
    res = validate(tracker, today=TODAY)
    assert res.errors == [] and res.unverifiable
    assert validate(tracker, today=TODAY, strict=True).errors


def test_frozen_plan_with_open_items_fails(repo: Path) -> None:
    items = [_item("F1", "planned", [{"path": "src/later.py"}])]
    res = validate(_tracker(repo, items, state="frozen"), today=TODAY)
    assert any("frozen but open items remain: F1" in e for e in res.errors)


# ---- status block, write, freeze ----
def test_status_block_render_and_replace() -> None:
    data = {
        "state": "open",
        "items": [
            {
                "id": "A",
                "title": "x | y",
                "closes": ["F1", "F2"],
                "status": "done",
                "adr": "ADR-9",
            },
            {"id": "B", "title": "b", "status": "blocked", "blocked_by": ["A"]},
            {"id": "C", "title": "c", "status": "carried", "carried_to": "v2"},
        ],
    }
    block = render(data)
    assert block.startswith("3 items: 1 done, 1 blocked, 1 carried. State: open.")
    assert "| A | x \\| y | F1, F2 | Done (ADR-9) |" in block
    assert "| B | b |  | Blocked (by A) |" in block
    assert "| C | c |  | Carried (to v2) |" in block
    text = f"head\n{BEGIN}\nold\n{END}\ntail"
    assert replace_block(text, "new") == f"head\n{BEGIN}\nnew\n{END}\ntail"
    with pytest.raises(ValueError):
        replace_block("no markers", "x")


def test_readme_out_of_date_then_write(repo: Path) -> None:
    _tracker(repo, [_item("A1", "done", [{"path": "src/feature.py"}], adr="ADR-1")])
    first = run([repo / "plan"])
    assert any("status block is out of date" in e for e in first[0].errors)
    written = run([repo / "plan"], write=True)
    assert written[0].errors == []
    readme = (repo / "plan" / "README.md").read_text()
    assert "| A1 | Item A1 |  | Done (ADR-1) |" in readme and readme.endswith("Tail.\n")
    assert run([repo / "plan"])[0].errors == []


def test_freeze(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _tracker(repo, [_item("A1", "planned", [{"path": "src/later.py"}])])
    run([repo / "plan"], write=True)
    res = run([repo / "plan"])[0]
    assert freeze_blockers(res) == ["A1 is planned"]
    args = argparse.Namespace(
        paths=[str(repo / "plan")],
        write=False,
        tests=False,
        strict=False,
        freeze="v1",
        json=True,
    )
    assert cmd_plan(args, HubPaths(repo)) == 1
    assert json.loads(capsys.readouterr().out)["blockers"] == ["A1 is planned"]
    _tracker(repo, [_item("A1", "done", [{"path": "src/feature.py"}])])
    run([repo / "plan"], write=True)
    args.json = False
    assert cmd_plan(args, HubPaths(repo)) == 0
    out = capsys.readouterr().out
    assert "can be frozen" in out and "never tags" in out
    assert _git(repo, "tag") == ""  # it never tags
    args.freeze = "v9"
    assert cmd_plan(args, HubPaths(repo)) == 1


def test_tracker_ids_feed_learn_check(repo: Path) -> None:
    _tracker(repo, [_item("D10 (ext.)", "planned", [{"path": "src/later.py"}])])
    assert tracker_ids([repo / "plan"]) == {"D10 (ext.)"}
    assert tracker_ids([repo / "nothing"]) == set()


# ---- workgraph's own plans ----
def test_workgraph_plans_pass_plan_check() -> None:
    results = run([REPO / "docs" / "architecture"])
    versions = {r.version for r in results}
    assert {"v3", "v4"} <= versions
    for res in results:
        assert res.errors == [], (res.tracker, res.errors)


def test_write_happens_before_evidence_reads_the_readme(repo: Path) -> None:
    """Evidence that reads the README sees the regenerated block (found live)."""
    readme_check = {"grep": {"path": "plan/README.md", "pattern": r"\| A1 \|"}}
    _tracker(repo, [_item("A1", "done", [{"path": "src/feature.py"}, readme_check])])
    assert any("A1: marked done" in e for e in run([repo / "plan"])[0].errors)
    assert run([repo / "plan"], write=True)[0].errors == []
