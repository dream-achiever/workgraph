# SPDX-License-Identifier: Apache-2.0
"""Phase 9 affected-tests recommendations (ADR-0027)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from workgraph.db import Database, Migrator
from workgraph.discovery.groups import RepoGroupStore, repo_key_for_path
from workgraph.graph.affected_tests import (
    build_affected_tests,
    classify_affected_tests,
    is_test_node,
    parse_impact_affected,
)
from workgraph.graph.blast_radius import BlastRadiusRequest
from workgraph.plugins.process import ProcessRunner


class _ImpactRunner:
    """ProcessRunner that returns a fixed CodeGraph impact -j payload."""

    def __init__(self, payload: dict[str, object]) -> None:
        self.payload = payload
        self.calls: list[list[str]] = []

    def run(
        self, argv: list[str], *, timeout: float, cwd: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        del timeout, cwd
        self.calls.append(list(argv))
        if "impact" in argv:
            return subprocess.CompletedProcess(argv, 0, json.dumps(self.payload), "")
        return subprocess.CompletedProcess(argv, 1, "", "unexpected")


def _real_git(path: Path) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init"], cwd=path, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "t@t.com"],
        cwd=path,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "t"],
        cwd=path,
        check=True,
        capture_output=True,
    )
    (path / "README").write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "add", "README"], cwd=path, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init"],
        cwd=path,
        check=True,
        capture_output=True,
    )
    return path.resolve()


def test_is_test_node_prefers_kind() -> None:
    ok, reason = is_test_node(name="foo", file_path="src/foo.py", kind="test_function")
    assert ok is True
    assert "kind=" in reason


def test_is_test_node_path_and_name_heuristics() -> None:
    assert is_test_node(
        name="test_probe", file_path="tests/test_mcp_context.py", kind="function"
    )[0]
    assert is_test_node(
        name="RetryServiceTest",
        file_path="src/test/java/com/x/RetryServiceTest.java",
        kind="function",
    )[0]
    assert (
        is_test_node(
            name="probe_freshness",
            file_path="src/workgraph/mcp/freshness.py",
            kind="function",
        )[0]
        is False
    )
    # Bare Test* without test path / filename must not false-positive.
    assert (
        is_test_node(
            name="TextureLoader", file_path="src/gfx/texture.py", kind="function"
        )[0]
        is False
    )


def test_classify_filters_to_tests_only() -> None:
    nodes = parse_impact_affected(
        json.dumps(
            {
                "symbol": "probe_freshness",
                "affected": [
                    {
                        "name": "probe_freshness",
                        "kind": "function",
                        "filePath": "src/workgraph/mcp/freshness.py",
                        "startLine": 125,
                    },
                    {
                        "name": "test_probe_freshness_stale_when_graphify_lags",
                        "kind": "function",
                        "filePath": "tests/test_mcp_context.py",
                        "startLine": 205,
                    },
                    {
                        "name": "test_mcp_context.py",
                        "kind": "file",
                        "filePath": "tests/test_mcp_context.py",
                        "startLine": 1,
                    },
                ],
            }
        )
    )
    tests = classify_affected_tests(nodes)
    names = {t.name for t in tests}
    assert "probe_freshness" not in names
    assert "test_probe_freshness_stale_when_graphify_lags" in names
    assert "test_mcp_context.py" in names


def test_build_affected_tests_marks_source_cli(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    repo = _real_git(tmp_path / "workgraph-like")
    sha = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
    ).strip()
    gdir = repo / "graphify-out"
    gdir.mkdir()
    (gdir / "graph.json").write_text(
        json.dumps({"built_at_commit": sha}), encoding="utf-8"
    )

    db = Database(data / "workgraph.sqlite3")
    Migrator(db).migrate()
    groups = RepoGroupStore(db)
    groups.create("solo")
    groups.add_member("solo", repo_key_for_path(repo))

    payload = {
        "symbol": "probe_freshness",
        "affected": [
            {
                "name": "probe_freshness",
                "kind": "function",
                "filePath": "src/workgraph/mcp/freshness.py",
                "startLine": 125,
            },
            {
                "name": "test_probe_freshness_rejects_foreign_built_at_commit",
                "kind": "function",
                "filePath": "tests/test_mcp_context.py",
                "startLine": 227,
            },
        ],
    }
    runner: ProcessRunner = _ImpactRunner(payload)
    text = build_affected_tests(
        BlastRadiusRequest(
            repo="workgraph-like",
            symbol="probe_freshness",
            group_name="solo",
        ),
        groups=groups,
        runner=runner,
    )
    assert "workgraph_affected_tests" in text
    assert "source=cli" in text
    assert "test_probe_freshness_rejects_foreign_built_at_commit" in text
    assert "probe_freshness (" not in text.split("## Affected tests")[-1]
    assert any("impact" in c for c in runner.calls)  # type: ignore[attr-defined]
    db.close()


def test_build_affected_tests_unknown_repo(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    db = Database(data / "workgraph.sqlite3")
    Migrator(db).migrate()
    groups = RepoGroupStore(db)
    groups.create("g")
    with pytest.raises(KeyError, match="not in group"):
        build_affected_tests(
            BlastRadiusRequest(repo="missing", symbol="X", group_name="g"),
            groups=groups,
            runner=_ImpactRunner({"affected": []}),
        )
    db.close()
