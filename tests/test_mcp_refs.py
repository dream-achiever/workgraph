# SPDX-License-Identifier: Apache-2.0
"""Tests for ADR-0035 Option (a) ``workgraph_refs`` (structural reference scan)."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

import pytest

from workgraph.db import Database, Migrator
from workgraph.discovery.groups import RepoGroupStore, repo_key_for_path
from workgraph.mcp.context import ContextError
from workgraph.mcp.refs import RefsRequest, build_refs
from workgraph.mcp.server import create_mcp_server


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


def _group_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Path, Path]:
    """Two-member group under an isolated WORKGRAPH_DATA_DIR."""
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("WORKGRAPH_DATA_DIR", str(data))
    monkeypatch.delenv("WORKGRAPH_GROUP", raising=False)
    config = tmp_path / "workgraph.toml"
    config.write_text(f'schema_version = 1\ndata_dir = "{data}"\n', encoding="utf-8")
    a = _real_git(tmp_path / "alpha")
    b = _real_git(tmp_path / "beta")
    db = Database(data / "workgraph.sqlite3")
    Migrator(db).migrate()
    store = RepoGroupStore(db)
    store.create("fixture")
    store.add_member("fixture", repo_key_for_path(a))
    store.add_member("fixture", repo_key_for_path(b))
    db.close()
    return config, a, b


def test_symbol_match_in_config_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, a, _b = _group_fixture(tmp_path, monkeypatch)
    (a / "app.properties").write_text(
        "downstream.service=payments-api\n", encoding="utf-8"
    )
    out = build_refs(
        RefsRequest(
            symbol="payments-api",
            active_file=str(a / "README"),
            config_path=config,
            cwd=a,
            repos=("alpha",),
        )
    )
    assert "source=local_scan" in out
    assert "### alpha" in out
    assert "app.properties:1:downstream.service=payments-api" in out


def test_no_match_says_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config, a, _b = _group_fixture(tmp_path, monkeypatch)
    out = build_refs(
        RefsRequest(
            symbol="nonexistent-service",
            active_file=str(a / "README"),
            config_path=config,
            cwd=a,
            repos=("alpha",),
        )
    )
    assert "(no matches in any searched repo)" in out


def test_empty_symbol_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config, a, _b = _group_fixture(tmp_path, monkeypatch)
    with pytest.raises(ContextError, match="symbol must not be empty"):
        build_refs(
            RefsRequest(
                symbol="",
                active_file=str(a / "README"),
                config_path=config,
                cwd=a,
            )
        )


def test_self_repo_name_excluded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A repo never matches its own name inside its own files (config_refs.py
    self-exclusion, reused unchanged — see ADR-0035 scope limits)."""
    config, a, _b = _group_fixture(tmp_path, monkeypatch)
    (a / "app.properties").write_text("some.key=alpha\n", encoding="utf-8")
    out = build_refs(
        RefsRequest(
            symbol="alpha",
            active_file=str(a / "README"),
            config_path=config,
            cwd=a,
            repos=("alpha",),
        )
    )
    assert "(no matches in any searched repo)" in out


def test_max_matches_omitted_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, a, _b = _group_fixture(tmp_path, monkeypatch)
    lines = "".join(f"svc.{i}.name=target-symbol\n" for i in range(5))
    (a / "app.properties").write_text(lines, encoding="utf-8")
    out = build_refs(
        RefsRequest(
            symbol="target-symbol",
            active_file=str(a / "README"),
            config_path=config,
            cwd=a,
            repos=("alpha",),
            max_matches_per_repo=2,
        )
    )
    assert "# omitted: 3 matches (hit max_matches_per_repo=2)" in out


def test_per_repo_timeout_marks_timed_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, a, _b = _group_fixture(tmp_path, monkeypatch)
    import workgraph.mcp.refs as refs_mod

    real = refs_mod._refs_one_repo

    def slow(repo_path: Path, **kwargs):  # type: ignore[no-untyped-def]
        time.sleep(2.0)
        return real(repo_path, **kwargs)

    monkeypatch.setattr(refs_mod, "_refs_one_repo", slow)
    out = build_refs(
        RefsRequest(
            symbol="anything",
            active_file=str(a / "README"),
            config_path=config,
            cwd=a,
            repos=("alpha",),
            timeout_seconds=0.3,
        )
    )
    assert "# timed_out: alpha" in out
    assert "source=local_scan" in out


def test_workgraph_refs_registered_in_tool_catalog(tmp_path: Path) -> None:
    mcp = create_mcp_server(config_path=tmp_path / "workgraph.toml")
    tool = mcp._tool_manager.get_tool("workgraph_refs")
    assert tool is not None
    assert tool.fn is not None
