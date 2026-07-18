# SPDX-License-Identifier: Apache-2.0
"""Optional e2e: ``workgraph watch`` against real codegraph + graphify."""

from __future__ import annotations

import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from workgraph.config import AppConfig, DiscoveryConfig
from workgraph.db import JobStatus
from workgraph.discovery import ManualGitStateWatch
from workgraph.watch import build_watch_app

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


def _real_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    _git(path, "init")
    _git(path, "config", "user.email", "t@t.com")
    _git(path, "config", "user.name", "t")
    (path / "mod.py").write_text("def mod() -> int:\n    return 1\n", encoding="utf-8")
    _git(path, "add", "mod.py")
    _git(path, "commit", "-m", "init")
    return path


def test_watch_once_cli_real_plugins(tmp_path: Path) -> None:
    root = tmp_path / "src"
    repo = _real_repo(root / "app")
    config_path = tmp_path / "workgraph.toml"
    data_dir = tmp_path / "data"
    config_path.write_text(
        f"""
schema_version = 1
data_dir = "{data_dir}"

[discovery]
roots = ["{root}"]
debounce_ms = 0
rescan_seconds = 60
""",
        encoding="utf-8",
    )

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "workgraph",
            "watch",
            "--config",
            str(config_path),
            "--once",
            "--log-level",
            "INFO",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=180,
    )
    assert result.returncode == 0, result.stderr + "\n" + result.stdout
    assert (repo / ".codegraph").is_dir()
    assert (repo / "graphify-out" / "graph.json").is_file()


def test_watch_loop_commit_triggers_sync(tmp_path: Path) -> None:
    """Live loop with ManualGitStateWatch + real plugins (avoids FS-event flake)."""
    root = tmp_path / "src"
    repo = _real_repo(root / "app")
    watch = ManualGitStateWatch()
    config = AppConfig(
        data_dir=tmp_path / "data",
        discovery=DiscoveryConfig(
            roots=(root,),
            debounce_ms=0,
            rescan_seconds=60,
        ),
    )
    app = build_watch_app(
        config=config,
        database_path=tmp_path / "data" / "db.sqlite3",
        git_watch=watch,
        configure_logs=True,
    )

    thread = threading.Thread(
        target=lambda: app.run(install_signals=False),
        name="watch-e2e",
        daemon=True,
    )
    thread.start()

    deadline = time.time() + 90
    while time.time() < deadline:
        if (repo / ".codegraph").is_dir() and (
            repo / "graphify-out" / "graph.json"
        ).is_file():
            break
        time.sleep(0.25)
    else:
        failed = app.jobs.list_jobs(status=JobStatus.FAILED)
        app.request_stop()
        thread.join(timeout=10)
        pytest.fail(
            "initial discover sync produced no indexes; "
            f"failed_jobs={[j.last_error for j in failed]}"
        )

    (repo / "mod.py").write_text("def mod() -> int:\n    return 2\n", encoding="utf-8")
    _git(repo, "add", "mod.py")
    _git(repo, "commit", "-m", "bump")

    repo_id = app.repos.list_repos()[0].id
    succeeded_before = len(app.jobs.list_jobs(status=JobStatus.SUCCEEDED))
    watch.emit(repo_id, "HEAD")

    deadline = time.time() + 90
    while time.time() < deadline:
        if len(app.jobs.list_jobs(status=JobStatus.SUCCEEDED)) > succeeded_before:
            break
        time.sleep(0.25)
    else:
        app.request_stop()
        thread.join(timeout=10)
        pytest.fail("no successful repo.sync after commit+HEAD emit")

    app.request_stop()
    thread.join(timeout=30)
    assert not thread.is_alive()
    assert (repo / ".codegraph").is_dir()
    assert (repo / "graphify-out" / "graph.json").is_file()
