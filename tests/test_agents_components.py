# SPDX-License-Identifier: Apache-2.0
"""Component skills at run time: file owners, harvest gate, context, staleness."""

from __future__ import annotations

import argparse
import datetime as dt
import os
import subprocess
from pathlib import Path

import pytest

from workgraph.agents import HubPaths, components, lessons, worklog

T0 = dt.datetime(2026, 11, 9, 10, 0, tzinfo=dt.UTC)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "shop"
    (root / "src/orders").mkdir(parents=True)
    (root / "src/billing").mkdir(parents=True)
    (root / "src/orders/api.py").write_text("def create():\n    return 1\n")
    (root / "src/billing/invoice.py").write_text("X = 1\n")
    (root / "README.md").write_text("shop\n")
    _git(root, "init", "-q")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "add", ".")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")
    return root


def _skill(hub: HubPaths, name: str, repo: Path, globs: str, ref: str = "") -> Path:
    path = hub.skills_dir / name / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    ref = ref or _git(repo, "rev-parse", "--short", "HEAD")
    path.write_text(
        f'---\nname: {name}\ndescription: "Use when changing {name}"\n'
        f"metadata:\n  area: shop\n  repo: {repo}\n  paths: {globs}\n---\n\n"
        f"# {name}\n\nOwns: one job.\nLast verified: 2026-11-09 at shop@{ref}\n\n"
        "## Where\n\n| What | Path | Proof |\n|---|---|---|\n"
        "| create | `src/orders/api.py` | `src/orders/api.py:1` |\n"
    )
    old = (T0 - dt.timedelta(days=1)).timestamp()
    os.utime(path, (old, old))
    return path


@pytest.fixture
def hub(tmp_path: Path, repo: Path) -> HubPaths:
    paths = HubPaths(tmp_path / "home")
    paths.agents_dir.mkdir(parents=True)
    _skill(paths, "cmp-shop-orders", repo, '["src/orders/**"]')
    return paths


def _item(hub: HubPaths, repo: Path, files: list[str]) -> str:
    item = worklog.start_item(
        hub,
        "Fix order",
        "demo",
        agent="claude",
        repo_path=str(repo),
        files=files,
        now=T0,
    )
    return str(item["id"])


def test_load_reads_paths_and_ignores_plain_skills(hub: HubPaths) -> None:
    plain = hub.skills_dir / "e2e-x" / "SKILL.md"
    plain.parent.mkdir(parents=True)
    plain.write_text("---\nname: e2e-x\ndescription: d\n---\nbody\n")
    comps = components.load(hub)
    assert [c.name for c in comps] == ["cmp-shop-orders"]
    assert comps[0].paths == ("src/orders/**",)


def test_resolve_relative_absolute_hub_and_conflict(hub: HubPaths, repo: Path) -> None:
    res = components.resolve(
        hub,
        [
            "src/orders/api.py",
            str(repo / "src/billing/invoice.py"),
            str(hub.skills_dir / "cmp-shop-orders/SKILL.md"),
        ],
        str(repo),
    )
    assert res.owned == {"cmp-shop-orders": ["src/orders/api.py"]}
    assert res.unmapped == [str(repo / "src/billing/invoice.py")]  # hub file skipped
    _skill(hub, "cmp-shop-all", repo, '["src/**"]')
    clash = components.resolve(hub, ["src/orders/api.py"], str(repo))
    assert clash.conflicts == {"src/orders/api.py": ["cmp-shop-all", "cmp-shop-orders"]}
    assert "shop/src/orders/api.py" in components.overlaps(hub)


def test_gate_off_without_component_skills(tmp_path: Path, repo: Path) -> None:
    bare = HubPaths(tmp_path / "bare")
    bare.agents_dir.mkdir(parents=True)
    iid = worklog.start_item(bare, "t", "demo", agent="c", files=["x.py"], now=T0)["id"]
    assert worklog.set_status(bare, iid, "done", agent="c", now=T0)["status"] == "done"


def test_gate_refuses_until_harvested(hub: HubPaths, repo: Path) -> None:
    iid = _item(hub, repo, ["src/orders/api.py", "src/billing/invoice.py"])
    with pytest.raises(ValueError, match="cmp-shop-orders"):
        worklog.set_status(hub, iid, "done", agent="claude", now=T0)
    # extend is refused while the skill was not touched after the item started
    with pytest.raises(ValueError, match="not changed since"):
        worklog.harvest_item(hub, iid, extend=["cmp-shop-orders"], now=T0)
    (hub.skills_dir / "cmp-shop-orders/SKILL.md").touch()
    _, gaps = worklog.harvest_item(hub, iid, extend=["cmp-shop-orders"], now=T0)
    assert len(gaps) == 1 and "unmapped" in gaps[0]
    with pytest.raises(ValueError, match="at least"):
        worklog.harvest_item(hub, iid, skip_unmapped="no", now=T0)
    _, gaps = worklog.harvest_item(
        hub, iid, skip_unmapped="billing typo only, nothing reusable", now=T0
    )
    assert gaps == []
    assert (
        worklog.set_status(hub, iid, "done", agent="claude", now=T0)["status"] == "done"
    )


def test_skip_all_and_create(hub: HubPaths, repo: Path) -> None:
    iid = _item(hub, repo, ["src/orders/api.py"])
    with pytest.raises(ValueError, match="no skill"):
        worklog.harvest_item(hub, iid, create=["cmp-shop-missing"], now=T0)
    _, gaps = worklog.harvest_item(
        hub, iid, skip_all="docs-only change, no facts", now=T0
    )
    assert gaps == []


def test_cli_harvest_and_done(
    hub: HubPaths, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    iid = _item(hub, repo, ["src/orders/api.py"])
    parser = argparse.ArgumentParser()
    worklog.add_work_parser(parser.add_subparsers(dest="agents_command"))

    def run(argv: list[str]) -> int:
        return worklog.cmd_work(parser.parse_args(argv), hub, now=T0)

    assert run(["work", "status", iid, "done"]) == 1
    assert "work harvest" in capsys.readouterr().err
    assert run(["work", "harvest", iid]) == 0
    assert "still needed" in capsys.readouterr().out
    assert (
        run(["work", "harvest", iid, "--skip", "cmp-shop-orders", "read-only review"])
        == 0
    )
    assert "harvest complete" in capsys.readouterr().out
    assert run(["work", "status", iid, "done"]) == 0


def test_context_lists_touched_first(hub: HubPaths, repo: Path) -> None:
    _skill(hub, "cmp-shop-billing", repo, '["src/billing/*"]')
    (repo / "src/orders/api.py").write_text("def create():\n    return 2\n")
    (repo / "README.md").write_text("changed\n")
    lines = components.context_lines(hub, repo / "src")
    assert lines[0].startswith("- `cmp-shop-orders` (owns files you changed")
    assert lines[1] == "- `cmp-shop-billing`"
    assert "no component skill yet" in lines[-1]
    assert components.context_lines(hub, repo.parent) == []


def test_stale_when_owned_or_cited_file_moves(hub: HubPaths, repo: Path) -> None:
    assert components.stale(hub) == []
    (repo / "src/orders/api.py").write_text("def create():\n    return 3\n")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qam", "change")
    [item] = components.stale(hub)
    assert item.name == "cmp-shop-orders" and "src/orders/api.py" in item.reasons[0]
    _skill(hub, "cmp-shop-orders", repo, '["src/orders/**"]', ref="deadbee")
    assert "not found locally" in components.stale(hub)[0].reasons[0]


def test_suggest_and_retag_lesson(hub: HubPaths) -> None:
    text = "Changed src/orders/api.py default without testing the ID search"
    assert components.suggest(hub, text) == ["cmp-shop-orders"]
    assert components.suggest(hub, "orders were slow") == []
    lid, _ = lessons.add_lesson(hub, "rules", text, "test ID search too")
    new = lessons.retag_lesson(hub, lid, "skill:cmp-shop-orders")
    [(got, entry)] = lessons.list_lessons(hub, "pending")
    assert got == new != lid and entry["retagged_from"] == ["rules"]
    with pytest.raises(ValueError, match="component must be"):
        lessons.retag_lesson(hub, new, "cmp-shop-orders")


def test_stats_counts_harvested_items(hub: HubPaths, repo: Path) -> None:
    iid = _item(hub, repo, ["src/orders/api.py"])
    worklog.harvest_item(hub, iid, skip_all="nothing reusable learned here", now=T0)
    worklog.set_status(hub, iid, "done", agent="claude", now=T0)
    data = components.stats(hub, days=3650, now=T0 + dt.timedelta(hours=1))
    assert data["components"] == 1
    assert data["closed_with_files"] == 1 and data["closed_harvested"] == 1


def test_stale_accepts_shortened_citations(hub: HubPaths, repo: Path) -> None:
    skill = hub.skills_dir / "cmp-shop-orders/SKILL.md"
    skill.write_text(
        skill.read_text()
        + "| a | `orders/api.py:1` and `src/.../api.py:2` | `gone/x.py:3` |\n"
    )
    [item] = components.stale(hub)
    assert item.reasons == ["cited file gone/x.py no longer exists"]


def test_suggest_with_dashed_area(hub: HubPaths, repo: Path) -> None:
    path = _skill(hub, "cmp-admin-ui-funnel-listing", repo, '["README.md"]')
    path.write_text(path.read_text().replace("area: shop", "area: admin-ui"))
    text = "Changed funnel listing default status to blank"
    assert components.suggest(hub, text) == ["cmp-admin-ui-funnel-listing"]
