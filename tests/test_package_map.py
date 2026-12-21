# SPDX-License-Identifier: Apache-2.0
"""The package map in ARCHITECTURE.md matches the code (ADR-0105).

Refresh it with ``uv run python scripts/package_map.py --write``."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import package_map  # noqa: E402


def test_the_package_map_in_architecture_md_matches_the_code() -> None:
    text = package_map.DOC.read_text(encoding="utf-8")
    assert package_map.problems(text, package_map.rows()) == []


def test_a_new_package_or_a_big_change_makes_the_map_stale() -> None:
    rows = package_map.rows()
    text = package_map.render(rows)
    assert package_map.problems(text, rows) == []
    grown = [
        (
            r
            if r.name != "workgraph.graph"
            else package_map.Row(r.layer, r.name, r.modules, r.lines * 2, r.purpose)
        )
        for r in rows
    ]
    extra = package_map.Row("core", "workgraph.newpkg", 1, 10, "New.")
    bad = package_map.problems(text, [*grown, extra])
    assert "missing row: workgraph.newpkg" in bad
    assert any(b.startswith("workgraph.graph: ") for b in bad)
    assert package_map.problems("no map here", rows) != []
