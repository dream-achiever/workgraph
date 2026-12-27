# SPDX-License-Identifier: Apache-2.0
"""Regression: empty discovery.roots must still use real FS git watches."""

from __future__ import annotations

import os
import subprocess
import threading
import time
from pathlib import Path

import pytest

from helpers_tools import requires_codegraph_and_graphify
from workgraph.config import AppConfig, DiscoveryConfig, PluginConfig
from workgraph.db import JobStatus
from workgraph.discovery import WatchdogGitStateWatch
from workgraph.discovery.models import JOB_KIND_REPO_SYNC
from workgraph.framework import build_container
from workgraph.watch import build_watch_app


def test_empty_roots_uses_watchdog_backend(tmp_path: Path) -> None:
    """Default/empty roots scan $HOME but must not install ManualGitStateWatch."""
    from workgraph.db import Database
    from workgraph.discovery import DiscoveryService

    container = build_container(
        config=AppConfig(
            data_dir=tmp_path / "data",
            discovery=DiscoveryConfig(roots=(), rescan_seconds=3600),
        ),
        database_path=tmp_path / "db.sqlite3",
        configure_logs=False,
        start_discovery=False,
    )
    discovery = container.resolve(DiscoveryService)
    assert isinstance(discovery.watch, WatchdogGitStateWatch)
    discovery.watch.close()
    container.resolve(Database).close()


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        # a global trace2 tool (git-ai) writes refs/notes seconds after a commit
        env={
            **os.environ,
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1",
        },
        capture_output=True,
        text=True,
    )


def _real_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    _git(path, "init")
    _git(path, "config", "user.email", "t@t.com")
    _git(path, "config", "user.name", "t")
    (path / "mod.py").write_text("def mod() -> int:\n    return 1\n", encoding="utf-8")
    _git(path, "add", "mod.py")
    _git(path, "commit", "-m", "init")
    return path


@requires_codegraph_and_graphify
def test_watchdog_commit_triggers_plugin_sync(tmp_path: Path) -> None:
    """Real WatchdogGitStateWatch: commit (HEAD/refs) → repo.sync → both plugins.

    ADR-0017: worktree edits and ``git add`` (index) do **not** enqueue sync.
    This test asserts that filtering and proves the FS→scheduler→plugin path.
    """
    root = tmp_path / "src"
    repo = _real_repo(root / "app")
    config = AppConfig(
        data_dir=tmp_path / "data",
        discovery=DiscoveryConfig(
            roots=(root,),
            debounce_ms=100,
            rescan_seconds=3600,
        ),
        plugins=(
            PluginConfig(name="codegraph", command=("codegraph",), enabled=True),
            PluginConfig(name="graphify", command=("graphify",), enabled=True),
        ),
    )
    app = build_watch_app(
        config=config,
        database_path=tmp_path / "data" / "db.sqlite3",
        configure_logs=True,
        # Product default WatchdogGitStateWatch (no Manual inject).
    )
    assert isinstance(app.discovery.watch, WatchdogGitStateWatch)

    thread = threading.Thread(
        target=lambda: app.run(install_signals=False),
        name="watchdog-e2e",
        daemon=True,
    )
    thread.start()

    try:
        deadline = time.time() + 120
        while time.time() < deadline:
            if (repo / ".codegraph").is_dir() and (
                repo / "graphify-out" / "graph.json"
            ).is_file():
                break
            time.sleep(0.25)
        else:
            failed = app.jobs.list_jobs(status=JobStatus.FAILED)
            pytest.fail(
                "initial discover sync produced no indexes; "
                f"failed_jobs={[j.last_error for j in failed]}"
            )

        cg_db = repo / ".codegraph" / "codegraph.db"
        gf_json = repo / "graphify-out" / "graph.json"
        assert cg_db.is_file()
        mtime_cg_before = cg_db.stat().st_mtime
        mtime_gf_before = gf_json.stat().st_mtime
        succeeded_before = len(
            [
                j
                for j in app.jobs.list_jobs(status=JobStatus.SUCCEEDED)
                if j.kind == JOB_KIND_REPO_SYNC
            ]
        )

        # Worktree edit alone must NOT enqueue (ADR-0017).
        (repo / "mod.py").write_text(
            "def mod() -> int:\n    return 2\n", encoding="utf-8"
        )
        time.sleep(0.8)
        pending_after_edit = [
            j
            for j in app.jobs.list_jobs(status=JobStatus.PENDING)
            if j.kind == JOB_KIND_REPO_SYNC
        ]
        assert pending_after_edit == [], (
            "worktree edit must not enqueue repo.sync (ADR-0017); "
            f"got {len(pending_after_edit)} pending"
        )

        # git add touches index — observe-only, must not enqueue.
        _git(repo, "add", "mod.py")
        time.sleep(0.8)
        pending_after_add = [
            j
            for j in app.jobs.list_jobs(status=JobStatus.PENDING)
            if j.kind == JOB_KIND_REPO_SYNC
        ]
        assert (
            pending_after_add == []
        ), "git add (index) must not enqueue repo.sync (ADR-0017)"

        # Commit updates HEAD/refs — primary trigger.
        _git(repo, "commit", "-m", "bump")

        deadline = time.time() + 120
        while time.time() < deadline:
            succeeded = [
                j
                for j in app.jobs.list_jobs(status=JobStatus.SUCCEEDED)
                if j.kind == JOB_KIND_REPO_SYNC
            ]
            if len(succeeded) > succeeded_before:
                break
            time.sleep(0.25)
        else:
            pytest.fail("no successful repo.sync after commit (HEAD/refs FS event)")

        # Allow plugin CLIs to finish writing artifacts.
        deadline = time.time() + 60
        while time.time() < deadline:
            if (
                cg_db.stat().st_mtime > mtime_cg_before
                or gf_json.stat().st_mtime > mtime_gf_before
            ):
                break
            time.sleep(0.25)

        assert cg_db.stat().st_mtime >= mtime_cg_before
        assert gf_json.stat().st_mtime >= mtime_gf_before
        # At least one artifact should have been refreshed after the commit sync.
        assert (
            cg_db.stat().st_mtime > mtime_cg_before
            or gf_json.stat().st_mtime > mtime_gf_before
        ), "expected CodeGraph or Graphify artifact mtime to advance after commit sync"
    finally:
        app.request_stop()
        thread.join(timeout=30)
        assert not thread.is_alive()
