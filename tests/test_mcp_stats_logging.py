# SPDX-License-Identifier: Apache-2.0
"""ADR-0033 Phase A: MCP handler instrumentation writes `tool_call_log` rows
(Investigation 041) without ever breaking the caller's actual response.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from workgraph.db import Database, Migrator
from workgraph.discovery.groups import RepoGroupStore, repo_key_for_path
from workgraph.graph.models import EDGE_TYPE_CONFIG_REFERENCE
from workgraph.graph.store import CrossRepoEdgeStore
from workgraph.mcp.server import create_mcp_server
from workgraph.stats import ToolCallLogStore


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
        ["git", "config", "user.name", "t"], cwd=path, check=True, capture_output=True
    )
    (path / "README").write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "add", "README"], cwd=path, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init"], cwd=path, check=True, capture_output=True
    )
    return path.resolve()


def _write_config(
    config_path: Path, *, data_dir: Path, stats_enabled: bool = True
) -> None:
    config_path.write_text(
        f"""
schema_version = 1
data_dir = "{data_dir.as_posix()}"

[stats]
enabled = {"true" if stats_enabled else "false"}
""",
        encoding="utf-8",
    )


def _rows(data_dir: Path) -> list[dict[str, object]]:
    db = Database(data_dir / "workgraph.sqlite3")
    Migrator(db).migrate()
    try:
        return [dict(r) for r in db.fetchall("SELECT * FROM tool_call_log")]
    finally:
        db.close()


def _fixture(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Real 2-repo group with one config_reference edge: (config, dps, binder)."""
    data = tmp_path / "data"
    data.mkdir()
    dps = _real_git(tmp_path / "campaign-dps")
    binder = _real_git(tmp_path / "binder")

    db = Database(data / "workgraph.sqlite3")
    Migrator(db).migrate()
    groups = RepoGroupStore(db)
    edges = CrossRepoEdgeStore(db)
    groups.create("campaign")
    groups.add_member("campaign", repo_key_for_path(dps))
    groups.add_member("campaign", repo_key_for_path(binder))
    group = groups.get_by_name("campaign")
    assert group is not None
    edges.replace_group_edges(
        group.id,
        [
            (
                EDGE_TYPE_CONFIG_REFERENCE,
                str(dps),
                "supported.clients=binder",
                str(binder),
                "binder",
                1.0,
                {"key": "supported.clients"},
            )
        ],
    )
    db.close()

    config_path = tmp_path / ".workgraph.toml"
    _write_config(config_path, data_dir=data)
    return config_path, dps, binder


def test_coupled_repos_success_logs_ok_true_and_cross_repo_hit_true(
    tmp_path: Path,
) -> None:
    config_path, _dps, _binder = _fixture(tmp_path)
    mcp = create_mcp_server(config_path=config_path)
    fn = mcp._tool_manager.get_tool("workgraph_coupled_repos").fn
    result = fn(repo="campaign-dps", group="campaign")
    assert "workgraph_coupled_repos" in result

    rows = _rows(tmp_path / "data")
    assert len(rows) == 1
    row = rows[0]
    assert row["tool"] == "workgraph_coupled_repos"
    assert row["group_name"] == "campaign"
    assert row["ok"] == 1
    assert row["cross_repo_hit"] == 1
    assert row["response_bytes"] == len(result.encode("utf-8"))
    assert row["duration_ms"] >= 0


def test_coupled_repos_no_edges_logs_cross_repo_hit_false(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    lone = _real_git(tmp_path / "lone-repo")
    db = Database(data / "workgraph.sqlite3")
    Migrator(db).migrate()
    groups = RepoGroupStore(db)
    groups.create("solo")
    groups.add_member("solo", repo_key_for_path(lone))
    db.close()
    config_path = tmp_path / ".workgraph.toml"
    _write_config(config_path, data_dir=data)

    mcp = create_mcp_server(config_path=config_path)
    fn = mcp._tool_manager.get_tool("workgraph_coupled_repos").fn
    fn(repo="lone-repo", group="solo")

    rows = _rows(data)
    assert len(rows) == 1
    assert rows[0]["ok"] == 1
    assert rows[0]["cross_repo_hit"] == 0


def test_blast_radius_unknown_repo_logs_ok_false(tmp_path: Path) -> None:
    config_path, _dps, _binder = _fixture(tmp_path)
    mcp = create_mcp_server(config_path=config_path)
    fn = mcp._tool_manager.get_tool("workgraph_blast_radius").fn
    result = fn(repo="does-not-exist", symbol="X", group="campaign")
    assert result.startswith("error: ")

    rows = _rows(tmp_path / "data")
    assert len(rows) == 1
    assert rows[0]["tool"] == "workgraph_blast_radius"
    assert rows[0]["ok"] == 0


def test_search_empty_pattern_logs_ok_false_and_cross_repo_hit_none(
    tmp_path: Path,
) -> None:
    config_path, _dps, _binder = _fixture(tmp_path)
    mcp = create_mcp_server(config_path=config_path)
    fn = mcp._tool_manager.get_tool("workgraph_search").fn
    result = fn(pattern="")
    assert result.startswith("error: ")

    rows = _rows(tmp_path / "data")
    assert len(rows) == 1
    assert rows[0]["tool"] == "workgraph_search"
    assert rows[0]["ok"] == 0
    assert rows[0]["cross_repo_hit"] is None


def test_stats_disabled_produces_zero_writes(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    lone = _real_git(tmp_path / "lone-repo")
    db = Database(data / "workgraph.sqlite3")
    Migrator(db).migrate()
    groups = RepoGroupStore(db)
    groups.create("solo")
    groups.add_member("solo", repo_key_for_path(lone))
    db.close()
    config_path = tmp_path / ".workgraph.toml"
    _write_config(config_path, data_dir=data, stats_enabled=False)

    mcp = create_mcp_server(config_path=config_path)
    fn = mcp._tool_manager.get_tool("workgraph_coupled_repos").fn
    fn(repo="lone-repo", group="solo")

    assert _rows(data) == []


def test_log_write_failure_never_breaks_the_tool_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path, _dps, _binder = _fixture(tmp_path)

    def _boom(self: ToolCallLogStore, **kwargs: object) -> None:
        raise RuntimeError("simulated log-write failure")

    monkeypatch.setattr(ToolCallLogStore, "record", _boom)  # type: ignore[attr-defined]

    mcp = create_mcp_server(config_path=config_path)
    fn = mcp._tool_manager.get_tool("workgraph_coupled_repos").fn
    result = fn(repo="campaign-dps", group="campaign")
    assert "workgraph_coupled_repos" in result

    # The write raised inside _log_call's own broad except — no row landed,
    # but the real tool response above was returned unaffected either way.
    assert _rows(tmp_path / "data") == []
