# SPDX-License-Identifier: Apache-2.0
"""Stage C of ADR-0105: core package cycles broken for real (not ignored)."""

from __future__ import annotations

import ast
from datetime import timedelta
from pathlib import Path

import pytest

import workgraph

SRC = Path(workgraph.__file__).resolve().parent


def _imported(pkg: str) -> set[str]:
    """Every module named by an import anywhere in ``pkg`` (TYPE_CHECKING too)."""
    out: set[str] = set()
    for f in (SRC / pkg).rglob("*.py"):
        for n in ast.walk(ast.parse(f.read_text())):
            if isinstance(n, ast.ImportFrom) and n.module:
                out.add(n.module)
            elif isinstance(n, ast.Import):
                out.update(a.name for a in n.names)
    return out


def test_discovery_names_no_scheduler_module() -> None:
    bad = {m for m in _imported("discovery") if m.startswith("workgraph.scheduler")}
    assert bad == set()


def test_real_schedulers_fit_the_discovery_protocols() -> None:
    from workgraph.discovery import service
    from workgraph.scheduler import Scheduler

    sched: service.Scheduler = Scheduler()
    sched.schedule("x", timedelta(seconds=1))
    assert "x" not in sched.tick()
    sched.unschedule("x")
    from workgraph.scheduler.repo_work import RepoWorkScheduler

    assert callable(getattr(RepoWorkScheduler, "signal", None))


# (importer package, imported package): the edge that closed a cycle and is
# gone now. Each row fails on the code before its fix.
CUT = [
    ("workgraph.agents.credentials", "workgraph.agents.connections"),
    ("workgraph.agents.bundle_import", "workgraph.agents.bundle"),
    ("workgraph.agents.capabilities", "workgraph.agents.doctor"),
]


@pytest.fixture(scope="module")
def graph():  # type: ignore[no-untyped-def]
    import grimp

    return grimp.build_graph("workgraph", cache_dir=None)


@pytest.mark.parametrize(("importer", "imported"), CUT)
def test_cycle_edge_is_gone(graph, importer: str, imported: str) -> None:  # type: ignore[no-untyped-def]
    def inside(m: str, pkg: str) -> bool:
        return m == pkg or m.startswith(pkg + ".")

    back = sorted(
        f"{a} -> {b}"
        for a in graph.modules
        if inside(a, importer)
        for b in graph.find_modules_directly_imported_by(a)
        if inside(b, imported)
    )
    assert back == [], "this import closed a package cycle (ADR-0105)"
