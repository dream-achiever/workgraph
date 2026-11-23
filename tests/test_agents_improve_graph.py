# SPDX-License-Identifier: Apache-2.0
"""Feature graph (ADR-0080): units, links, dependents, gaps, facts, CLI."""

from __future__ import annotations

import argparse
import datetime as dt
import subprocess
from pathlib import Path

import pytest

from workgraph.agents.evolve.signals import from_features
from workgraph.agents.improve import cli, facts, graph, units


def _w(path: Path, text: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _commit(repo: Path, msg: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", msg)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """pkg/ with a container `hub` (10+ entries, one subpackage) and plain units."""
    root = tmp_path / "src" / "pkg"
    _w(root / "__init__.py", "__version__ = '1'\n")
    _w(root / "core.py", "X = 1\n")
    hub = root / "hub"
    _w(hub / "__init__.py")
    _w(
        hub / "ctx.py",
        "from pkg import core\n\n"
        "def data(agents_dir):\n    return agents_dir / 'study'\n",
    )
    _w(hub / "study" / "__init__.py")
    _w(
        hub / "study" / "run.py",
        "from pkg.hub import ctx\nfrom ..hub import ctx as c2\n\n"
        "def go(agents_dir):\n    return agents_dir / 'study'\n",
    )
    _w(
        hub / "evolve.py",
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n    from pkg.hub import brief\n\n"
        "def run():\n    from pkg.hub.study import run as r  # lazy\n    return r\n",
    )
    _w(hub / "brief.py", "from pkg.hub import evolve\n")
    for i in range(6):
        _w(hub / f"m{i}.py", "\n".join(["x = 1"] * 40) + "\n")
    _w(
        hub / "cli.py",
        "\n".join(f"from pkg.hub import m{i}" for i in range(6))
        + "\nfrom pkg.hub import study, evolve, brief, ctx\n",
    )
    _w(tmp_path / "tests" / "test_study.py", "from pkg.hub.study import run\n")
    _w(tmp_path / "tests" / "test_brief.py", "from pkg.hub import brief\n")
    _git(tmp_path, "init", "-q")
    _commit(tmp_path, "init")
    return tmp_path


def test_units_split_containers_and_find_new_features(repo: Path) -> None:
    lay = units.layout(repo)
    assert lay is not None and lay.package == "pkg" and lay.containers == {"hub"}
    g = graph.build(repo, history=False)
    assert g is not None
    assert {"core", "hub", "hub.ctx", "hub.study", "hub.evolve", "hub.cli"} <= set(
        g.units
    )
    _w(repo / "src" / "pkg" / "hub" / "career.py", "from pkg.hub import study\n")
    g2 = graph.build(repo, history=False)
    assert g2 is not None and "hub.career" in g2.units  # a new feature joins by itself
    assert "hub.career" in g2.dependents("hub.study", 1)


def test_links_count_lazy_and_relative_imports_not_type_checking(repo: Path) -> None:
    g = graph.build(repo, history=False)
    assert g is not None
    assert g.deps["hub.evolve"] == {"hub.study"}  # lazy counted, TYPE_CHECKING not
    assert "hub.ctx" in g.deps["hub.study"]  # absolute and relative
    assert "hub" not in g.deps["hub.study"]  # `from pkg.hub import ctx` is not `hub`
    assert g.shared == {"agents_dir/study": {"hub.ctx", "hub.study"}}


def test_dependents_depth_and_dispatcher_stop(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    g = graph.build(repo, history=False)
    assert g is not None
    assert g.dependents("hub.ctx", 1) == {"hub.study", "hub.cli"}
    assert g.dependents("hub.ctx", 2) == {"hub.study", "hub.cli", "hub.evolve"}
    assert {"hub.brief"} <= g.dependents("hub.ctx")
    monkeypatch.setattr(graph, "DISPATCHER_MIN", 5)
    assert "hub.cli" in g.dispatchers()


def test_affected_selects_dependents_tests(repo: Path) -> None:
    g = graph.build(repo, history=False)
    assert g is not None
    res = g.affected(["src/pkg/hub/study/run.py"], depth=2)
    assert res.changed == ["hub.study"]
    assert set(res.dependents) == {"hub.evolve", "hub.cli", "hub.brief"}
    assert res.tests == ["tests/test_brief.py", "tests/test_study.py"]
    assert g.affected(["README.md"]).changed == []


def test_gaps_untested_cross_and_hidden(repo: Path) -> None:
    for i in range(3):  # m0 and m1 change together, with no link between them
        for m in ("m0", "m1"):
            p = repo / "src" / "pkg" / "hub" / f"{m}.py"
            p.write_text(p.read_text() + f"y{i} = {i}\n")
        _commit(repo, f"pair {i}")
    g = graph.build(repo)
    assert g is not None
    gaps = g.gaps()
    assert {x["unit"] for x in gaps["untested"]} >= {"hub.m0", "hub.m1"}
    assert gaps["cross_untested"] == [
        {"data": "agents_dir/study", "units": ["hub.ctx", "hub.study"]}
    ]
    assert gaps["hidden_links"] == [{"units": ["hub.m0", "hub.m1"], "commits": 3}]


def test_feature_facts_reach_evolve(repo: Path) -> None:
    now = dt.datetime.now()
    lines = facts.repo_facts(repo, now)
    assert any("has no test file" in x for x in lines)
    assert any("cross feature on shared data agents_dir/study" in x for x in lines)
    assert any("changed in 1 commits this week" in x for x in lines)
    sig = from_features([repo, repo / "missing"], now)
    assert sig and sig[0].id == "F1" and all(s.kind == "feature" for s in sig)


def _run(argv: list[str]) -> int:
    p = argparse.ArgumentParser()
    cli.add_improve_parser(p.add_subparsers(dest="cmd"))
    return cli.cmd_improve(p.parse_args(["improve", *argv]))


def test_cli(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _run(["graph", "--repo", str(repo)]) == 0
    assert "feature units in pkg" in capsys.readouterr().out
    assert _run(["show", "hub.study", "--repo", str(repo), "--json"]) == 0
    assert '"direct_dependents"' in capsys.readouterr().out
    assert _run(["show", "stud", "--repo", str(repo)]) == 2
    assert "did you mean hub.study" in capsys.readouterr().out
    _w(repo / "src" / "pkg" / "hub" / "ctx.py", "from pkg import core\n# edit\n")
    assert _run(["affected", "--repo", str(repo)]) == 0
    assert "changed: hub.ctx" in capsys.readouterr().out
    assert _run(["gaps", "--repo", str(repo), "--strict"]) == 1
    assert _run(["graph", "--mermaid", "--repo", str(repo)]) == 0
    assert "flowchart LR" in capsys.readouterr().out
    assert _run(["graph", "--repo", str(repo / "tests")]) == 2
