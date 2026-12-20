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
    ("workgraph.agents.schedule", "workgraph.agents.localmodels"),
    ("workgraph.agents.components", "workgraph.agents.worklog"),
    ("workgraph.agents.mcp_gate", "workgraph.agents.mcp_proxy"),
    ("workgraph.agents.lifecycle", "workgraph.agents.mcp_admin"),
    ("workgraph.agents.handoff", "workgraph.agents.hooks"),
    ("workgraph.agents.health", "workgraph.agents.doctor"),
    ("workgraph.agents.schedule", "workgraph.agents.brief"),
    ("workgraph.agents.trigger", "workgraph.agents.sync"),
    ("workgraph.agents.terminal", "workgraph.agents.sync"),
    ("workgraph.agents.review_rank", "workgraph.agents.review"),
    ("workgraph.agents.patch_stage", "workgraph.agents.pending"),
    ("workgraph.agents.pending", "workgraph.agents.cli"),
    ("workgraph.agents.localmodels", "workgraph.agents.cli"),
    ("workgraph.agents.mcp_wrap", "workgraph.agents.mcp_admin"),
    ("workgraph.agents.mcp_clients", "workgraph.agents.mcp_admin"),
    ("workgraph.agents.mcp_clients", "workgraph.agents.mcp_scopes"),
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


# (old module, name, new module): names split out of a module that stays
SPLIT = (
    [
        ("workgraph.agents.hooks", "HANDOFF_EVENTS", "workgraph.agents.handoff.config"),
        ("workgraph.agents.mcp_admin", "launch_entry", "workgraph.agents.mcp_wrap"),
    ]
    + [
        ("workgraph.agents.mcp_proxy", n, "workgraph.agents.mcp_refusal")
        for n in (
            "NO_WORKAROUND",
            "SQL_READ_KEYWORDS",
            "SQL_SIDE_EFFECTS",
            "SQL_AMBIGUOUS",
            "SQL_DML",
            "SQL_INTO",
            "MONGO_FORBIDDEN",
            "AWS_READ_OPS",
            "AWS_SECRET_OPS",
            "strip_sql_comments_and_literals",
            "sql_refusal",
            "mongo_refusal",
            "aws_refusal",
        )
    ]
    + [
        (
            "workgraph.agents.mcp_clients",
            n,
            "workgraph.agents.mcp_export",
        )
        for n in (
            "sync_json_client",
            "sync_codex",
            "sync_toml_client",
            "sync_claude",
            "sync_all_clients",
        )
    ]
)


@pytest.mark.parametrize(("old", "name", "new"), SPLIT)
def test_split_name_still_resolves_from_the_old_module(
    old: str, name: str, new: str
) -> None:
    import importlib

    mod = importlib.import_module(old)
    assert getattr(mod, name) is getattr(importlib.import_module(new), name)
    assert name in dir(mod)
    ns: dict[str, object] = {}
    exec(f"from {old} import {name} as got", ns)
    assert ns["got"] is getattr(importlib.import_module(new), name)


def test_moved_names_unknown_name_and_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    import types

    from workgraph import wiring

    mod = types.ModuleType("wg_test_old")
    monkeypatch.setitem(__import__("sys").modules, "wg_test_old", mod)
    mod.kept = 1  # type: ignore[attr-defined]
    get, dir_ = wiring.moved_names("wg_test_old", {"dumps": "json"})
    assert get("dumps") is __import__("json").dumps
    assert dir_() == sorted(set(vars(mod)) | {"dumps"})
    with pytest.raises(AttributeError, match="no attribute 'nope'"):
        get("nope")
    monkeypatch.setenv(wiring.WARN_ENV, "1")
    with pytest.warns(DeprecationWarning, match="moved to json"):
        get("dumps")


def test_resync_reaches_the_patched_orchestrator(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from workgraph.agents import resync, sync

    seen: list[object] = []
    monkeypatch.setattr(sync, "run_sync", lambda *a, **k: seen.append((a, k)) or "r")
    assert resync.run_sync("p", projects=False) == "r"
    assert seen == [(("p",), {"projects": False})]


def test_health_snapshot_reaches_the_patched_doctor(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import datetime as dt

    from workgraph.agents import HubPaths, doctor
    from workgraph.agents.health import providers, run

    saved: list[object] = []
    monkeypatch.setattr(doctor, "run_doctor", lambda paths: ["finding"])
    monkeypatch.setattr(providers, "save_doctor", lambda p, f, now: saved.append(f))
    run._snapshot_doctor(HubPaths(tmp_path), dt.datetime(2026, 12, 20, 9, 0))
    assert saved == [["finding"]]


def test_component_stats_reach_the_patched_work_log(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import datetime as dt

    from workgraph.agents import HubPaths, components, worklog

    now = dt.datetime(2026, 12, 20, 9, 0, tzinfo=dt.UTC)
    item = {"status": "done", "files": ["a.py"], "updated": now.isoformat()}
    monkeypatch.setattr(worklog, "_all_items", lambda p, proj, include_done: [item])
    monkeypatch.setattr(components, "load", lambda paths: [])
    got = components.stats(HubPaths(tmp_path), now=now)
    assert got["components"] == 0
    assert got["closed_with_files"] == 1


def test_failure_advice_reaches_the_patched_delegate(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from types import SimpleNamespace

    from workgraph.agents import HubPaths
    from workgraph.agents.localmodels import delegate
    from workgraph.agents.schedule import runner
    from workgraph.agents.schedule.model import Job, Step

    seen: list[str] = []

    def fake(paths: object, kind: str, text: str, **_k: object) -> object:
        seen.append(kind)
        return SimpleNamespace(label="m", text="restart it", model="x")

    monkeypatch.setattr(delegate, "run", fake)
    job = Job(name="j", steps=[Step(["true"], 5)], every_minutes=5)
    assert runner._advise(HubPaths(tmp_path), job, "boom") == "[m] restart it"
    assert seen == ["draft"]
