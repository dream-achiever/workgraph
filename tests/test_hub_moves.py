# SPDX-License-Identifier: Apache-2.0
"""Stage C of ADR-0105: modules moved down to the hub layer to break package
cycles. Each old path is the same module object as the new one (imports,
``module:func`` references and monkeypatches keep working), and the hub module
loads without importing any feature package."""

from __future__ import annotations

import importlib
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import import_contracts as ic

# (old path, new path, a public function the old path's callers use)
MOVES = [
    (
        "workgraph.agents.localmodels.hours",
        "workgraph.agents.hub.model_hours",
        "load_safe",
    ),
    ("workgraph.agents.localmodels.holidays", "workgraph.agents.hub.holidays", None),
    ("workgraph.agents.localmodels.wfh", "workgraph.agents.hub.wfh", None),
    (
        "workgraph.agents.localmodels.policy",
        "workgraph.agents.hub.model_policy",
        "power_state",
    ),
    ("workgraph.agents.study.config", "workgraph.agents.hub.study_config", "load"),
    ("workgraph.agents.study.llm", "workgraph.agents.hub.llm", "parse_json"),
    ("workgraph.agents.study.feeds", "workgraph.agents.hub.feeds", "read_body"),
    ("workgraph.agents.study.notifier", "workgraph.agents.hub.notifier", "ensure_app"),
    (
        "workgraph.agents.study.notifier_swift",
        "workgraph.agents.hub.notifier_swift",
        None,
    ),
    ("workgraph.agents.brief.macos", "workgraph.agents.hub.macos", "notify"),
    (
        "workgraph.agents.brief.schedule",
        "workgraph.agents.hub.brief_launchd",
        "plist_file",
    ),
    ("workgraph.agents.evolve.config", "workgraph.agents.hub.evolve_config", "load"),
    ("workgraph.agents.learn.config", "workgraph.agents.hub.learn_config", "load"),
    (
        "workgraph.agents.learn.ledger",
        "workgraph.agents.hub.learn_ledger",
        "ledger_path",
    ),
    ("workgraph.agents.career.store", "workgraph.agents.hub.career_store", "read_obj"),
    (
        "workgraph.agents.career.pipeline",
        "workgraph.agents.hub.career_pipeline",
        "load",
    ),
    ("workgraph.agents.improve.complete", "workgraph.agents.hub.complete", None),
    ("workgraph.agents.improve.metrics", "workgraph.agents.hub.metrics", None),
    (
        "workgraph.agents.study.claims",
        "workgraph.agents.hub.claims",
        "split",
    ),
    (
        "workgraph.agents.career.config",
        "workgraph.agents.hub.career_config",
        "load",
    ),
    (
        "workgraph.agents.career.stories_star",
        "workgraph.agents.hub.stories_star",
        "star",
    ),
    (
        "workgraph.agents.study.curriculum",
        "workgraph.agents.hub.curriculum",
        "load_roles",
    ),
    (
        "workgraph.agents.plan.evidence",
        "workgraph.agents.hub.plan_evidence",
        "run_check",
    ),
    (
        "workgraph.agents.plan.tracker",
        "workgraph.agents.hub.plan_tracker",
        "tracker_ids",
    ),
]


# core modules moved down from workgraph.mcp so graph no longer imports mcp
CORE_MOVES = [
    ("workgraph.mcp.merge", "workgraph.graph.merge", "lexical_score"),
    ("workgraph.mcp.ranking", "workgraph.graph.ranking", None),
    ("workgraph.mcp.freshness", "workgraph.graph.freshness", "probe_freshness"),
]


@pytest.mark.parametrize(("old", "new", "func"), MOVES + CORE_MOVES)
def test_old_path_is_the_moved_module(old: str, new: str, func: str | None) -> None:
    moved = importlib.import_module(new)
    assert importlib.import_module(old) is moved
    assert sys.modules[old] is moved
    parent, _, leaf = old.rpartition(".")
    assert getattr(importlib.import_module(parent), leaf) is moved


@pytest.mark.parametrize(
    ("old", "new", "func"), [m for m in MOVES + CORE_MOVES if m[2]]
)
def test_patch_at_old_path_reaches_the_moved_code(
    old: str, new: str, func: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake(*_a: object, **_k: object) -> str:
        return "patched"

    monkeypatch.setattr(f"{old}.{func}", fake)
    assert getattr(importlib.import_module(new), func) is fake


@pytest.mark.parametrize("new", sorted({m[1] for m in MOVES}))
def test_hub_module_loads_without_a_feature(new: str) -> None:
    assert ic.layer_of(new) == 2  # hub (0 platform, 1 core, 2 hub, 3 features)
    feats = sorted(ic.FEATURES)
    code = (
        f"import sys, {new}; F = {feats!r}; "
        "bad = sorted(m for m in sys.modules "
        "if any(m == f or m.startswith(f + '.') for f in F)); "
        "print(bad); sys.exit(1 if bad else 0)"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0, done.stdout + done.stderr[-400:]


def test_python_prefix_picks_uv_then_venv_then_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.evolve import probes
    from workgraph.agents.hub import pyrun

    assert probes._python_prefix is pyrun.python_prefix  # old name kept
    monkeypatch.setattr("shutil.which", lambda _n: "/bin/uv")
    assert pyrun.python_prefix(tmp_path) is None
    (tmp_path / ".venv" / "bin").mkdir(parents=True)
    (tmp_path / ".venv" / "bin" / "python").write_text("")
    assert pyrun.python_prefix(tmp_path) == [str(tmp_path / ".venv/bin/python"), "-m"]
    (tmp_path / "uv.lock").write_text("")
    assert pyrun.python_prefix(tmp_path) == ["/bin/uv", "run", "--quiet"]
    monkeypatch.setattr("shutil.which", lambda _n: None)
    assert pyrun.python_prefix(tmp_path)[1] == "-m"  # uv.lock but no uv: the venv


@pytest.mark.parametrize("new", sorted({m[1] for m in CORE_MOVES}))
def test_core_module_loads_without_mcp_or_the_hub(new: str) -> None:
    assert ic.layer_of(new) == 1  # core
    code = (
        f"import sys, {new}; "
        "bad = sorted(m for m in sys.modules "
        "if m.startswith(('workgraph.agents', 'workgraph.mcp'))); "
        "print(bad); sys.exit(1 if bad else 0)"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0, done.stdout + done.stderr[-400:]


def test_role_filter_line_is_one_function_at_both_paths() -> None:
    from workgraph.graph import blast_radius
    from workgraph.mcp import context

    assert context.role_filter_line is blast_radius.role_filter_line
    line = blast_radius.role_filter_line(
        "qa", [Path("/r/a"), Path("/r/b")], {"a": "qa", "b": "developer"}
    )
    assert line == (
        "# role filter: role=qa matches 1 of 2 members (a); "
        "unregistered checkouts are role=developer"
    )


def test_moved_curriculum_still_reads_the_builtin_toml() -> None:
    from workgraph.agents.study import curriculum

    assert curriculum.BUILTIN.is_file()
    assert curriculum.BUILTIN.parent.name == "study"
