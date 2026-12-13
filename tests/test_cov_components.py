# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents components`` CLI and the edge cases of loading, staleness
and lesson routing. A tiny local git repo and a hub in tmp_path; no network."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths, components


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "shop"
    (root / "src/orders").mkdir(parents=True)
    (root / "src/billing").mkdir(parents=True)
    (root / "src/orders/api.py").write_text("def create():\n    return 1\n")
    (root / "src/billing/invoice.py").write_text("X = 1\n")
    _git(root, "init", "-q")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "init")
    return root


def _skill(
    hub: HubPaths,
    name: str,
    repo: Path | str,
    globs: str,
    ref: str = "",
    body: str = "",
) -> Path:
    path = hub.skills_dir / name / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    verified = f"Last verified: 2026-11-09 at shop@{ref}\n" if ref else ""
    path.write_text(
        f'---\nname: {name}\ndescription: "Use when changing {name}"\n'
        f"metadata:\n  area: shop\n  repo: {repo}\n  paths: {globs}\n---\n\n"
        f"# {name}\n\n{verified}{body}"
    )
    return path


@pytest.fixture
def hub(tmp_path: Path, repo: Path) -> HubPaths:
    paths = HubPaths(tmp_path / "home")
    paths.agents_dir.mkdir(parents=True)
    head = _git(repo, "rev-parse", "--short", "HEAD")
    _skill(
        paths,
        "cmp-shop-orders",
        repo,
        '["src/orders/**"]',
        head,
        "| create | `src/orders/api.py:1` |\n",
    )
    _skill(paths, "cmp-shop-billing", repo, "src/billing/*, src/**/api.py", head)
    return paths


def _ns(**kw: Any) -> argparse.Namespace:
    return argparse.Namespace(**kw)


# ------------------------------------------------------------------ loading
def test_load_skips_bad_skills(hub: HubPaths) -> None:
    for name, text in {
        "no-front": "# plain skill\n",
        "bad-yaml": "---\n: [unclosed\n---\n",
        "list-front": "---\n- a\n- b\n---\n",
        "no-paths": "---\nname: x\nmetadata:\n  repo: /tmp\n---\n",
        "meta-str": "---\nname: y\nmetadata: text\n---\n",
    }.items():
        (hub.skills_dir / name).mkdir()
        (hub.skills_dir / name / "SKILL.md").write_text(text)
    names = sorted(c.name for c in components.load(hub))
    assert names == ["cmp-shop-billing", "cmp-shop-orders"]
    billing = next(c for c in components.load(hub) if c.name == "cmp-shop-billing")
    assert billing.paths == ("src/billing/*", "src/**/api.py")
    assert components.load(HubPaths(hub.home / "nowhere")) == []


def test_component_words() -> None:
    c = components.Component("cmp-admin-ui-funnel", Path("/r"), ("x",), Path("s"))
    assert c.words() == ["ui", "funnel"]
    d = components.Component(
        "cmp-admin-ui-funnel-listing", Path("/r"), ("x",), Path("s"), area="admin-ui"
    )
    assert d.words() == ["funnel", "listing"]


# ------------------------------------------------------------------ check_decision
def test_check_decision_rules(hub: HubPaths) -> None:
    assert "one of" in components.check_decision(hub, "x", "maybe", "", None)
    assert "at least" in components.check_decision(hub, "x", "skip", "short", None)
    assert (
        components.check_decision(hub, "x", "skip", "a long enough reason", None) == ""
    )
    assert "no skill at" in components.check_decision(hub, "ghost", "extend", "", None)
    assert components.check_decision(hub, "cmp-shop-orders", "extend", "", None) == ""
    later = dt.datetime.now(dt.UTC) + dt.timedelta(days=1)
    err = components.check_decision(hub, "cmp-shop-orders", "create", "", later)
    assert "was not changed since the item started" in err


def test_harvest_gaps_lists_many_unmapped(hub: HubPaths, repo: Path) -> None:
    item = {"files": ["a.txt", "b.txt", "c.txt", "d.txt"], "repo_path": str(repo)}
    gaps = components.harvest_gaps(hub, item)
    assert len(gaps) == 1 and "a.txt, b.txt, c.txt ..." in gaps[0]
    skip_all = {**item, "harvest": [{"component": "*", "decision": "skip"}]}
    assert components.harvest_gaps(hub, skip_all) == []


# ------------------------------------------------------------------ git failures
def test_git_errors_return_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert components._git(tmp_path, "status") == ""  # not a repo: rc != 0

    def boom(*a: Any, **k: Any) -> Any:
        raise subprocess.TimeoutExpired("git", 10)

    monkeypatch.setattr(components.subprocess, "run", boom)
    assert components._git(tmp_path, "status") == ""


def test_context_lines_limit_and_unmapped(hub: HubPaths, repo: Path) -> None:
    (repo / "src/orders/api.py").write_text("changed\n")
    (repo / "loose.txt").write_text("new\n")
    for i in range(3):
        _skill(hub, f"cmp-shop-extra{i}", repo, '["docs/*"]')
    lines = components.context_lines(hub, repo, limit=2)
    assert lines[0].startswith("- `cmp-shop-billing` (owns files you changed")
    assert any(line.startswith("- ... and") for line in lines)
    assert "have no component skill yet" in lines[-1]
    assert components.context_lines(hub, hub.home) == []


# ------------------------------------------------------------------ staleness
def test_stale_reasons(hub: HubPaths, repo: Path, tmp_path: Path) -> None:
    _skill(hub, "cmp-shop-gone", tmp_path / "missing", '["x/*"]', "abc")
    _skill(hub, "cmp-shop-noref", repo, '["src/billing/*"]')
    _skill(
        hub,
        "cmp-shop-badref",
        repo,
        '["src/billing/*"]',
        "deadbeef1",
        "`src/old/thing.py:3` and `src/.../api.py:1`\n",
    )
    first = _git(repo, "rev-parse", "--short", "HEAD")
    _skill(hub, "cmp-shop-moved", repo, '["src/**"]', first)
    for i in range(4):
        (repo / f"src/orders/m{i}.py").write_text("x\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "more")
    got = {s.name: s.reasons for s in components.stale(hub)}
    assert got["cmp-shop-gone"][0].startswith("repo ")
    assert got["cmp-shop-noref"] == ["no Last verified ref"]
    assert "cited file src/old/thing.py no longer exists" in got["cmp-shop-badref"]
    assert any("not found locally" in r for r in got["cmp-shop-badref"])
    assert not any("api.py" in r for r in got["cmp-shop-badref"])
    moved = got["cmp-shop-moved"][0]
    assert moved.startswith("4 owned/cited file(s) changed") and "(+1)" in moved


def test_stale_report_empty_and_full(hub: HubPaths) -> None:
    today = dt.date(2026, 12, 1)
    empty = components.stale_report(hub, [], today)
    assert "(2026-12-01, 0)" in empty and "matches its repo" in empty
    full = components.stale_report(
        hub, [components.Staleness("cmp-x", "", ["a", "b"])], today
    )
    assert "- `cmp-x` (verified at ?): a; b" in full


# ------------------------------------------------------------------ suggest
def test_suggest_by_path_name_and_words(hub: HubPaths, repo: Path) -> None:
    assert components.suggest(hub, "broke src/billing/invoice.py") == [
        "cmp-shop-billing"
    ]
    assert "cmp-shop-billing" in components.suggest(hub, "see lib/api.py")
    _skill(hub, "cmp-shop-order-export", repo, '["src/export/*"]')
    assert components.suggest(hub, "The order export is slow") == [
        "cmp-shop-order-export"
    ]
    assert components.suggest(HubPaths(hub.home / "none"), "x") == []


# ------------------------------------------------------------------ CLI
def test_add_parser_parses() -> None:
    p = argparse.ArgumentParser()
    components.add_parser(p.add_subparsers(dest="c"))
    a = p.parse_args(["components", "stale", "--write", "--json"])
    assert a.components_command == "stale" and a.write and a.json
    assert p.parse_args(["components", "stats"]).days == 30


def test_cmd_list(hub: HubPaths, capsys: pytest.CaptureFixture[str]) -> None:
    assert components.cmd(_ns(components_command="list", json=False), hub) == 0
    assert "cmp-shop-orders" in capsys.readouterr().out
    assert components.cmd(_ns(components_command="list", json=True), hub) == 0
    rows = json.loads(capsys.readouterr().out)
    assert {r["name"] for r in rows} == {"cmp-shop-orders", "cmp-shop-billing"}


def test_cmd_resolve_conflict_and_json(
    hub: HubPaths, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = _ns(
        components_command="resolve",
        files=["src/orders/api.py", "src/billing/invoice.py", "README.md"],
        repo=str(repo),
        json=False,
    )
    assert components.cmd(args, hub) == 1
    out = capsys.readouterr().out
    assert "cmp-shop-billing: src/orders/api.py, src/billing/invoice.py" in out
    assert "(no component skill): README.md" in out
    assert "CONFLICT src/orders/api.py: cmp-shop-billing, cmp-shop-orders" in out
    args.files, args.json = ["src/billing/invoice.py"], True
    assert components.cmd(args, hub) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["owned"] == {"cmp-shop-billing": ["src/billing/invoice.py"]}


def test_cmd_context_suggest(
    hub: HubPaths, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert components.cmd(_ns(components_command="context", cwd=str(repo)), hub) == 0
    assert "- `cmp-shop-billing`" in capsys.readouterr().out
    args = _ns(components_command="context", cwd=str(hub.home))
    assert components.cmd(args, hub) == 0
    assert "no component skills for this folder" in capsys.readouterr().out
    args = _ns(components_command="suggest", text="src/billing/invoice.py")
    assert components.cmd(args, hub) == 0
    assert "skill:cmp-shop-billing" in capsys.readouterr().out
    args = _ns(components_command="suggest", text="nothing here")
    assert components.cmd(args, hub) == 0
    assert "no component match" in capsys.readouterr().out


def test_cmd_stale_writes_report(
    hub: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    args = _ns(components_command="stale", write=True, json=False)
    assert components.cmd(args, hub) == 0
    out = capsys.readouterr().out
    report = hub.agents_dir / "pending" / "components-stale.md"
    assert report.read_text() == out
    args = _ns(components_command="stale", write=False, json=True)
    assert components.cmd(args, hub) == 0
    assert isinstance(json.loads(capsys.readouterr().out), list)


def test_cmd_check_overlaps(hub: HubPaths, capsys: pytest.CaptureFixture[str]) -> None:
    assert components.cmd(_ns(components_command="check", json=False), hub) == 1
    out = capsys.readouterr().out
    assert "CONFLICT shop/src/orders/api.py" in out
    assert "2 component skill(s), 1 file(s) with two owners" in out
    assert components.cmd(_ns(components_command="check", json=True), hub) == 1
    assert "shop/src/orders/api.py" in json.loads(capsys.readouterr().out)


def test_cmd_stats_and_unknown(
    hub: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    args = _ns(components_command="stats", days=7, json=False)
    assert components.cmd(args, hub) == 0
    out = capsys.readouterr().out
    assert "components: 2" in out and "days: 7" in out
    args = _ns(components_command="stats", days=7, json=True)
    assert components.cmd(args, hub) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["repos"] == 1 and data["overlapping_files"] == 1
    assert components.cmd(_ns(components_command="nope"), hub) == 2
