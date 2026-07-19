# SPDX-License-Identifier: Apache-2.0
"""Tests for Phase 4 change_coupling (Decision 025)."""

from __future__ import annotations

import subprocess
from datetime import timedelta
from pathlib import Path

from workgraph.db import Database, Migrator
from workgraph.discovery.groups import RepoGroupStore, repo_key_for_path
from workgraph.graph import (
    EDGE_TYPE_CHANGE_COUPLING,
    CrossRepoEdgeStore,
    correlate_group,
)
from workgraph.graph.change_coupling import (
    GitCommit,
    change_coupling_edges,
    compute_coupling,
    parse_window,
)


def _real_git_repo(path: Path) -> Path:
    """Initialize a real git repo (not the discovery stub layout)."""
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "init", "-b", "main", str(path)],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(path), "config", "user.email", "test@example.com"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(path), "config", "user.name", "Test"],
        check=True,
        capture_output=True,
    )
    return path


def test_parse_window() -> None:
    assert parse_window(None) == timedelta(days=180)
    assert parse_window("90d") == timedelta(days=90)
    assert parse_window(timedelta(days=30)) == timedelta(days=30)


def test_harmonic_coverage_rates() -> None:
    # A: t=100,200  B: t=100+3600 (within 24h of first only)
    a = [
        GitCommit("a1", 1_000_000, "2020-01-01T00:00:00Z"),
        GitCommit("a2", 1_000_000 + 10 * 86400, "2020-01-11T00:00:00Z"),
    ]
    b = [
        GitCommit("b1", 1_000_000 + 3600, "2020-01-01T01:00:00Z"),
    ]
    conf, cov_a, cov_b, rate_a, rate_b, pairs = compute_coupling(
        a, b, proximity=timedelta(hours=24)
    )
    assert cov_a == 1 and cov_b == 1
    assert rate_a == 0.5 and rate_b == 1.0
    # harmonic mean of 0.5 and 1.0 = 2/3
    assert abs(conf - (2 * 0.5 * 1.0) / 1.5) < 1e-9
    assert pairs and pairs[0].src_sha == "a1"


def test_min_covered_suppresses_weak_pairs(tmp_path: Path) -> None:
    a = _real_git_repo(tmp_path / "alpha")
    b = _real_git_repo(tmp_path / "beta")
    _commit_at(a, "only-a", days_ago=10)
    # no overlapping activity → no edge
    rows, errors = change_coupling_edges(
        {"alpha": a, "beta": b},
        {"alpha": repo_key_for_path(a), "beta": repo_key_for_path(b)},
        lookback=timedelta(days=180),
    )
    assert errors == []
    assert rows == []


def test_coupled_repos_emit_edge(tmp_path: Path) -> None:
    a = _real_git_repo(tmp_path / "svc-a")
    b = _real_git_repo(tmp_path / "svc-b")
    # three paired days within 24h
    for i, day in enumerate((5, 12, 20)):
        _commit_at(a, f"a-{i}", days_ago=day, hour=10)
        _commit_at(b, f"b-{i}", days_ago=day, hour=12)

    rows, errors = change_coupling_edges(
        {"svc-a": a, "svc-b": b},
        {
            "svc-a": repo_key_for_path(a),
            "svc-b": repo_key_for_path(b),
        },
        lookback=timedelta(days=180),
    )
    assert errors == []
    assert len(rows) == 1
    edge = rows[0]
    assert edge[0] == EDGE_TYPE_CHANGE_COUPLING
    assert edge[5] > 0.0
    evidence = edge[6]
    assert evidence["src_covered"] >= 3
    assert evidence["dst_covered"] >= 3
    assert evidence["pairs"]
    assert "src_sha" in evidence["pairs"][0]


def test_one_bad_git_does_not_abort_group(tmp_path: Path) -> None:
    good = _real_git_repo(tmp_path / "good")
    bad = tmp_path / "not-a-git"
    bad.mkdir()
    _commit_at(good, "g1", days_ago=3)
    _commit_at(good, "g2", days_ago=4)
    _commit_at(good, "g3", days_ago=5)
    rows, errors = change_coupling_edges(
        {"good": good, "not-a-git": bad},
        {
            "good": repo_key_for_path(good),
            "not-a-git": str(bad.resolve()),
        },
    )
    assert any("git history failed" in e for e in errors)
    assert rows == []


def test_correlate_includes_change_coupling(tmp_path: Path) -> None:
    db = Database(tmp_path / "db.sqlite3")
    Migrator(db).migrate()
    groups = RepoGroupStore(db)
    edges = CrossRepoEdgeStore(db)
    groups.create("g")
    a = _real_git_repo(tmp_path / "alpha")
    b = _real_git_repo(tmp_path / "beta")
    for i, day in enumerate((2, 8, 15)):
        _commit_at(a, f"a{i}", days_ago=day, hour=9)
        _commit_at(b, f"b{i}", days_ago=day, hour=11)
    groups.add_member("g", repo_key_for_path(a))
    groups.add_member("g", repo_key_for_path(b))
    summary = correlate_group(
        groups, edges, "g", codegraph_client=False, coupling_window="180d"
    )
    assert summary["change_coupling"] == 1
    assert any(
        e.edge_type == EDGE_TYPE_CHANGE_COUPLING
        for e in edges.list_for_group(str(summary["group_id"]))
    )
    db.close()


def _commit_at(
    repo: Path, message: str, *, days_ago: int, hour: int = 12
) -> None:
    """Create a commit with a controlled committer date."""
    import os
    from datetime import UTC, datetime, timedelta

    (repo / "stamp.txt").write_text(f"{message}\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "stamp.txt"], check=True)
    when = datetime.now(UTC) - timedelta(days=days_ago)
    when = when.replace(hour=hour, minute=0, second=0, microsecond=0)
    iso = when.strftime("%Y-%m-%dT%H:%M:%S")
    env = {
        **os.environ,
        "GIT_AUTHOR_DATE": iso,
        "GIT_COMMITTER_DATE": iso,
    }
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", message],
        check=True,
        env=env,
        capture_output=True,
    )
