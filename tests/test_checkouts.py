# SPDX-License-Identifier: Apache-2.0
"""Checkout roles and pinned worktrees (ADR-0052)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from workgraph.__main__ import main
from workgraph.checkouts import CheckoutStore, describe, pin_worktree
from workgraph.db import Database, Migrator
from workgraph.mcp.server import create_mcp_server


def _git(*argv: str, cwd: Path) -> str:
    return subprocess.run(
        ["git", *argv], cwd=cwd, capture_output=True, text=True, check=True
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "svc"
    path.mkdir()
    _git("init", "-q", "-b", "main", cwd=path)
    _git("config", "user.email", "t@example.com", cwd=path)
    _git("config", "user.name", "t", cwd=path)
    for version in ("1.0.0", "1.1.0"):
        (path / "VERSION").write_text(version)
        _git("add", "-A", cwd=path)
        _git("commit", "-q", "-m", version, cwd=path)
        _git("tag", f"release-{version}", cwd=path)
    return path


@pytest.fixture
def store(tmp_path: Path) -> CheckoutStore:
    db = Database(tmp_path / "data" / "workgraph.sqlite3")
    Migrator(db).migrate()
    yield CheckoutStore(db)
    db.close()


def test_pin_creates_then_moves_a_detached_worktree(
    repo: Path, store: CheckoutStore
) -> None:
    checkout, action = pin_worktree(
        store, repo, "prod", "release-1.0.0", evidence="deploy pipeline 4711"
    )
    target = repo.parent / "svc-prod"
    assert action == "created" and checkout.path == target.resolve()
    assert (target / "VERSION").read_text() == "1.0.0"
    assert checkout.role == "deployed" and checkout.evidence == "deploy pipeline 4711"
    assert describe(checkout)["drifted"] is False

    moved, action = pin_worktree(store, repo, "prod", "release-1.1.0")
    assert action == "moved" and (target / "VERSION").read_text() == "1.1.0"
    assert moved.pinned_sha == _git("rev-parse", "release-1.1.0", cwd=repo)
    assert [c.path for c in store.list(role="deployed")] == [target.resolve()]


def test_pin_refuses_dirty_worktrees_unknown_refs_and_strangers(
    repo: Path, store: CheckoutStore, tmp_path: Path
) -> None:
    pin_worktree(store, repo, "prod", "release-1.0.0")
    target = repo.parent / "svc-prod"
    (target / "VERSION").write_text("hand edit")
    with pytest.raises(ValueError, match="uncommitted changes"):
        pin_worktree(store, repo, "prod", "release-1.1.0")
    with pytest.raises(ValueError, match="--fetch"):
        pin_worktree(store, repo, "x", "release-9.9.9")
    stranger = tmp_path / "elsewhere"
    stranger.mkdir()
    with pytest.raises(ValueError, match="not a worktree of"):
        pin_worktree(store, repo, "x", "release-1.0.0", path=stranger)


def test_drift_is_detected(repo: Path, store: CheckoutStore) -> None:
    checkout, _ = pin_worktree(store, repo, "prod", "release-1.0.0")
    _git("checkout", "-q", "--detach", "release-1.1.0", cwd=checkout.path)
    assert describe(checkout)["drifted"] is True


def test_cli_and_mcp_tool(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = tmp_path / "data"
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'schema_version = 1\ndata_dir = "{data}"\n')
    assert (
        main(
            [
                "worktree",
                "pin",
                str(repo),
                "prod",
                "--ref",
                "release-1.0.0",
                "--evidence",
                "release notes 1.0",
                "--config",
                str(cfg),
            ]
        )
        == 0
    )
    assert "created" in capsys.readouterr().out
    assert main(["worktree", "role", str(repo), "release", "--config", str(cfg)]) == 0
    capsys.readouterr()
    assert main(["worktree", "list", "--json", "--config", str(cfg)]) == 0
    rows = {Path(r["path"]).name: r for r in json.loads(capsys.readouterr().out)}
    assert rows["svc-prod"]["role"] == "deployed"
    assert rows["svc-prod"]["evidence"] == "release notes 1.0"
    assert rows["svc"]["role"] == "release"

    (tmp_path / "workgraph.toml").write_text(cfg.read_text())
    mcp = create_mcp_server(config_path=tmp_path / "workgraph.toml")
    tool = mcp._tool_manager.get_tool("workgraph_checkouts")
    assert tool is not None
    out = json.loads(tool.fn(role="deployed"))
    assert [Path(r["path"]).name for r in out] == ["svc-prod"]
    assert "no checkouts" in tool.fn(role="developer")
