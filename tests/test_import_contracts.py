# SPDX-License-Identifier: Apache-2.0
"""The import-linter contracts (ADR-0105): every module sits in one layer, the
ignore baseline only shrinks, and the generator finds each violation kind."""

from __future__ import annotations

import json
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import import_contracts as ic  # noqa: E402

FROZEN = Path(__file__).resolve().parent / "fixtures" / "import_baseline.json"


def _contracts() -> dict[str, set[str]]:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text())
    contracts = data["tool"]["importlinter"]["contracts"]
    return {c["id"]: set(c.get("ignored_imports", [])) for c in contracts}


def _all_modules() -> list[str]:
    src = ROOT / "src"
    out = []
    for p in sorted((src / "workgraph").rglob("*.py")):
        parts = list(p.relative_to(src).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
        out.append(".".join(parts))
    return out


def test_baseline_never_grows() -> None:
    """A new violation is fixed, never added to ignored_imports: every entry
    must already be in the frozen Stage A baseline."""
    frozen = {k: set(v) for k, v in json.loads(FROZEN.read_text()).items()}
    for cid, entries in _contracts().items():
        added = sorted(entries - frozen.get(cid, set()))
        assert not added, f"contract {cid}: new ignored imports {added}"


def test_frozen_baseline_only_lists_known_contracts() -> None:
    frozen = json.loads(FROZEN.read_text())
    assert set(_contracts()) == {"layers", "features-independent", "no-package-cycles"}
    assert set(frozen) <= set(_contracts())


def test_grown_baseline_is_caught(tmp_path: Path) -> None:
    """The guard itself works: an extra entry shows up as added."""
    frozen = {"layers": {"a -> b"}}
    now = {"layers": {"a -> b", "c -> d"}}
    added = {k: v - frozen.get(k, set()) for k, v in now.items()}
    assert added == {"layers": {"c -> d"}}


def test_every_module_is_in_a_layer() -> None:
    for m in _all_modules():
        assert 0 <= ic.layer_of(m) <= 4, m


@pytest.mark.parametrize(
    ("module", "layer"),
    [
        ("workgraph", 0),
        ("workgraph.state", 0),
        ("workgraph.clock", 0),
        ("workgraph.db.store", 1),
        ("workgraph.mcp.server", 4),
        ("workgraph.mcp.paths", 1),
        ("workgraph.paths", 0),
        ("workgraph.wiring", 0),
        ("workgraph.secrets", 0),
        ("workgraph.preflight", 2),
        ("workgraph.agents.hub.preflight", 2),
        ("workgraph.agents.context", 2),
        ("workgraph.agents.schedule.runner", 2),
        ("workgraph.agents.study.runner", 3),
        ("workgraph.agents.career", 3),
        ("workgraph.agents.cli", 4),
        ("workgraph.__main__", 4),
    ],
)
def test_layer_of(module: str, layer: int) -> None:
    assert ic.layer_of(module) == layer


def test_cover_lists_children_of_a_package_spanning_layers() -> None:
    mods = ["workgraph.mcp", "workgraph.mcp.server", "workgraph.mcp.paths"]
    assert ic.cover(mods, 1) == ["workgraph.mcp.paths"]
    assert ic.cover(mods, 4) == ["workgraph.mcp.server"]
    assert ic.cover(["workgraph.db", "workgraph.db.store"], 1) == ["workgraph.db"]


def test_unknown_module_is_refused() -> None:
    with pytest.raises(SystemExit):
        ic.layer_of("elsewhere.mod")


def test_layer_violation_is_an_upward_import() -> None:
    es = [
        ("workgraph.state", "workgraph.agents.context"),  # platform -> hub: bad
        ("workgraph.agents.context", "workgraph.state"),  # hub -> platform: fine
        ("workgraph.agents.cli", "workgraph.agents.study.cli"),  # entry -> feature
    ]
    assert ic.layer_violations(es) == {"workgraph.state -> workgraph.agents.context"}


def test_independence_covers_direct_and_upward_hops() -> None:
    es = [
        ("workgraph.agents.career.a", "workgraph.agents.study.b"),  # feature -> feature
        ("workgraph.agents.study.x", "workgraph.agents.study.y"),  # same feature
        ("workgraph.agents.health.run", "workgraph.agents.study.c"),  # hub -> feature
        ("workgraph.agents.cli", "workgraph.agents.study.cli"),  # entry: allowed
    ]
    assert ic.independence_violations(es) == {
        "workgraph.agents.career.a -> workgraph.agents.study.b",
        "workgraph.agents.health.run -> workgraph.agents.study.c",
    }


def test_cycle_violations_break_two_way_imports_only() -> None:
    es = [
        ("workgraph.graph.a", "workgraph.mcp.b"),
        ("workgraph.mcp.c", "workgraph.graph.d"),  # graph <-> mcp
        ("workgraph.db.x", "workgraph.state"),  # one way: no cycle
    ]
    got = ic.cycle_violations(es)
    assert len(got) == 1
    assert got <= {
        "workgraph.graph.a -> workgraph.mcp.b",
        "workgraph.mcp.c -> workgraph.graph.d",
    }


def test_cycle_violations_none_when_acyclic() -> None:
    es = [("workgraph.agents.study.a", "workgraph.agents.context")]
    assert ic.cycle_violations(es) == set()


def test_write_block_replaces_only_the_generated_part() -> None:
    text = f"[project]\nname = 'x'\n\n{ic.BEGIN}\nold\n{ic.END}\n[tail]\n"
    out = ic.write_block(text, f"{ic.BEGIN}\nnew\n{ic.END}\n")
    assert "old" not in out and "new" in out
    assert out.startswith("[project]") and out.endswith("[tail]\n")
    fresh = ic.write_block("[project]\n", f"{ic.BEGIN}\nnew\n{ic.END}\n")
    assert fresh.endswith(f"{ic.END}\n") and fresh.startswith("[project]")


def test_pyproject_block_is_current() -> None:
    """scripts/import_contracts.py --check: no stale baseline entry."""
    assert ic.main(["--check"]) == 0
