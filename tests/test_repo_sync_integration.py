# SPDX-License-Identifier: Apache-2.0
"""Optional integration: real repo.sync through WorkerPool.

Requires both ``codegraph`` and ``graphify`` on PATH; skipped otherwise.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from workgraph.config import AppConfig, PluginConfig, ToolConfig, ToolsConfig
from workgraph.db import Database, JobStatus, JobStore
from workgraph.discovery.models import (
    JOB_KIND_REPO_SYNC,
    DiscoveredRepo,
    fingerprint_git_dir,
)
from workgraph.discovery.store import RepoStore
from workgraph.framework import build_container
from workgraph.workers import WorkerPool

pytestmark = pytest.mark.skipif(
    shutil.which("codegraph") is None or shutil.which("graphify") is None,
    reason="codegraph and graphify CLIs both required",
)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )


def test_real_repo_sync_both_plugins(tmp_path: Path) -> None:
    repo = tmp_path / "proj"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "t@t.com")
    _git(repo, "config", "user.name", "t")
    (repo / "app.py").write_text(
        "def app() -> int:\n    return 1\n",
        encoding="utf-8",
    )
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "init")

    config = AppConfig(
        data_dir=tmp_path / "data",
        plugins=(
            PluginConfig(name="codegraph", command=("codegraph",), enabled=True),
            PluginConfig(name="graphify", command=("graphify",), enabled=True),
        ),
        tools=ToolsConfig(
            codegraph=ToolConfig(timeout_seconds=120.0),
            graphify=ToolConfig(timeout_seconds=120.0),
        ),
    )
    container = build_container(
        config=config, database_path=tmp_path / "data" / "db.sqlite3"
    )
    repos = container.resolve(RepoStore)
    jobs = container.resolve(JobStore)
    pool = container.resolve(WorkerPool)

    git_dir = repo / ".git"
    discovered = DiscoveredRepo(
        path=repo.resolve(),
        git_dir=git_dir.resolve(),
        fingerprint=fingerprint_git_dir(git_dir.resolve()),
    )
    row = repos.upsert_discovered(discovered)
    job = jobs.enqueue(
        JOB_KIND_REPO_SYNC,
        payload=json.dumps(
            {
                "repo_id": row.id,
                "path": str(repo.resolve()),
                "reason": "integration",
            }
        ),
        coalesce_key=f"repo-sync:{row.id}",
        max_attempts=1,
    )
    pool.poll_once()
    deadline = time.time() + 180
    while jobs.get(job.id).status == JobStatus.RUNNING and time.time() < deadline:
        time.sleep(0.05)
    pool.shutdown(wait=True)

    final = jobs.get(job.id)
    assert final.status == JobStatus.SUCCEEDED, final.last_error
    assert (repo / ".codegraph").is_dir()
    assert (repo / "graphify-out" / "graph.json").is_file()
    container.resolve(Database).close()
