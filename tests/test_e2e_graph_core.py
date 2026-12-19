# SPDX-License-Identifier: Apache-2.0
"""Smoke test (ADR-0104): the graph core end to end. The watch loop (the
daemon's worker path) discovers a 2-file repo and syncs it; the repo joins a
group through the CLI; MCP ``workgraph_search`` finds a symbol in it."""

from __future__ import annotations

import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

import e2e_hub
from workgraph.config import AppConfig, DiscoveryConfig, PluginConfig
from workgraph.db import JobStatus
from workgraph.discovery.models import JOB_KIND_REPO_SYNC, RepoStatus
from workgraph.mcp import server
from workgraph.watch import prepare_watch_app

pytestmark = pytest.mark.e2e
TOOLS = shutil.which("codegraph") is not None and shutil.which("graphify") is not None


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=e2e",
            "-c",
            "user.email=e2e@test",
            "-C",
            str(repo),
            *args,
        ],
        check=True,
        capture_output=True,
        env={"GIT_CONFIG_GLOBAL": "/dev/null", "PATH": "/usr/bin:/bin"},
    )


def _wait(pred: object, timeout: float = 15.0) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if callable(pred) and pred():
            return
        time.sleep(0.1)
    raise AssertionError(f"not reached within {timeout}s")


def test_watch_indexes_a_repo_and_mcp_search_finds_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    e2e_hub.make_hub(tmp_path, monkeypatch)
    repo = tmp_path / "src" / "tiny"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q")
    (repo / "a.py").write_text("def needle_alpha() -> int:\n    return 1\n")
    (repo / "b.py").write_text("from a import needle_alpha\n\nX = needle_alpha()\n")
    _git(repo, "add", "a.py", "b.py")
    _git(repo, "commit", "-q", "-m", "init")
    data = tmp_path / "data"
    cfg_file = tmp_path / "wg.toml"
    cfg_file.write_text(f'schema_version = 1\ndata_dir = "{data.as_posix()}"\n')
    monkeypatch.setenv("WORKGRAPH_DATA_DIR", str(data))
    monkeypatch.setenv("WORKGRAPH_CONFIG", str(cfg_file))
    monkeypatch.delenv("WORKGRAPH_GROUP", raising=False)
    plugins = (
        (
            PluginConfig(name="codegraph", command=("codegraph",), enabled=True),
            PluginConfig(name="graphify", command=("graphify",), enabled=True),
        )
        if TOOLS
        else ()
    )
    config = AppConfig(
        data_dir=data,
        discovery=DiscoveryConfig(
            roots=(tmp_path / "src",), debounce_ms=80, rescan_seconds=3600
        ),
        plugins=plugins,
    )
    app = prepare_watch_app(
        config=config, database_path=data / "workgraph.sqlite3", configure_logs=False
    )
    thread = threading.Thread(
        target=lambda: app.run(install_signals=False), daemon=True
    )
    thread.start()
    try:
        _wait(
            lambda: any(
                r.path.resolve() == repo.resolve()
                for r in app.repos.list_repos(status=RepoStatus.ACTIVE)
            )
        )
        _wait(
            lambda: any(
                j.kind == JOB_KIND_REPO_SYNC
                for j in app.jobs.list_jobs(status=JobStatus.SUCCEEDED)
            ),
            timeout=60.0 if TOOLS else 15.0,
        )
        if TOOLS:  # the real indexers ran on it
            assert (repo / ".codegraph").exists()
    finally:
        app.request_stop()
        thread.join(timeout=30)
    rc, out = e2e_hub.cli("repos", "group", "create", "e2e")
    assert rc == 0, out
    rc, out = e2e_hub.cli("repos", "group", "add", "e2e", str(repo))
    assert rc == 0, out
    mcp = server.create_mcp_server(config_path=cfg_file)
    search = mcp._tool_manager.get_tool("workgraph_search").fn
    got = search(pattern="needle_alpha", active_file=str(repo / "a.py"))
    assert "source=local_scan" in got, got
    assert "a.py:1:def needle_alpha() -> int:" in got
    assert "b.py:3:X = needle_alpha()" in got
