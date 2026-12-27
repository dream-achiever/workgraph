# SPDX-License-Identifier: Apache-2.0
"""Every git operation reaches the indexers, and a stop never blocks a repo
(ADR-0114)."""

from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import workgraph.__main__ as wg
from helpers_discovery import make_git_repo
from workgraph.config import AppConfig, DiscoveryConfig
from workgraph.db import Database, JobStatus, JobStore, Migrator
from workgraph.discovery import ManualGitStateWatch, RepoStatus, RepoStore
from workgraph.discovery.models import JOB_KIND_REPO_SYNC, resolve_git_dir
from workgraph.discovery.service import DiscoveryService
from workgraph.discovery.watcher import WatchdogGitStateWatch, _GitDirEventHandler
from workgraph.jobs import RepoSyncHandler
from workgraph.jobs.recovery import requeue_interrupted
from workgraph.main_update import _restore_watch_agent
from workgraph.plugins import PluginInfo, PluginManager
from workgraph.plugins.graphify import GraphifyPlugin
from workgraph.plugins.sync_state import (
    MemoryPluginSyncStateStore,
    SqlitePluginSyncStateStore,
)
from workgraph.scheduler import RepoWorkScheduler
from workgraph.watch import build_watch_app

GIT_ENV = {
    **os.environ,
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.com",
}


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args], check=True, env=GIT_ENV, capture_output=True
    )


@pytest.fixture
def db(tmp_path: Path) -> Any:
    database = Database(tmp_path / "wg.sqlite3")
    Migrator(database).migrate()
    yield database
    database.close()


# ---- triggers ----------------------------------------------------------------
def test_ref_update_by_rename_is_seen_at_its_destination(tmp_path: Path) -> None:
    seen: list[str] = []
    handler = _GitDirEventHandler("r", tmp_path, lambda _r, rel: seen.append(rel))

    def moved(src: str, dest: str) -> None:
        handler.dispatch(
            SimpleNamespace(
                event_type="moved",
                is_directory=False,
                src_path=str(tmp_path / src),
                dest_path=str(tmp_path / dest),
            )
        )

    moved("refs/heads/main.lock", "refs/heads/main")
    moved("index.lock", "index")
    assert seen == ["refs/heads/main"]


@pytest.mark.parametrize("where", ["main", "worktree"])
def test_real_git_operations_trigger_in_repo_and_linked_worktree(
    tmp_path: Path, where: str
) -> None:
    main = tmp_path / "main"
    main.mkdir()
    _git(main, "init", "-q", "-b", "main")
    (main / "a.py").write_text("x = 0\n")
    _git(main, "add", ".")
    _git(main, "commit", "-qm", "0")
    _git(main, "worktree", "add", "-q", str(tmp_path / "wt"), "-b", "feat")
    repo = main if where == "main" else tmp_path / "wt"
    git_dir = resolve_git_dir(repo)
    assert git_dir is not None

    def commit() -> None:
        (repo / "a.py").write_text(f"x = {time.time_ns()}\n")
        _git(repo, "commit", "-qam", "n")

    def amend_with_packed_refs() -> None:
        _git(repo, "pack-refs", "--all")
        _git(repo, "commit", "-q", "--amend", "-m", "amended")

    operations: dict[str, Callable[[], None]] = {
        "commit": commit,
        "reset": lambda: _git(repo, "reset", "-q", "--hard", "HEAD~1"),
        "amend": amend_with_packed_refs,
        "switch": lambda: _git(repo, "switch", "-qc", "other"),
    }
    seen: list[str] = []
    watch = WatchdogGitStateWatch()
    try:
        watch.watch("r", git_dir, lambda _r, rel: seen.append(rel))
        time.sleep(1.0)  # FSEvents may still deliver the setup's own events
        for name, run in operations.items():
            seen.clear()
            run()
            deadline = time.monotonic() + 5
            while not seen and time.monotonic() < deadline:
                time.sleep(0.05)
            assert seen, f"git {name} in the {where} triggered no sync"
            time.sleep(0.5)  # let this operation's last events pass
    finally:
        watch.close()


# ---- interrupted jobs ----------------------------------------------------------
def test_job_of_a_killed_daemon_no_longer_blocks_its_repo(tmp_path: Path) -> None:
    make_git_repo(tmp_path / "src" / "app")
    app = build_watch_app(
        config=AppConfig(
            data_dir=tmp_path / "data",
            discovery=DiscoveryConfig(roots=(tmp_path / "src",), debounce_ms=0),
        ),
        database_path=tmp_path / "wg.sqlite3",
        git_watch=ManualGitStateWatch(),
        configure_logs=False,
    )
    (repo_id,) = app.discovery.reconcile()
    killed = app.jobs.claim_next(now="9999-01-01T00:00:00+00:00")
    assert killed is not None and killed.status is JobStatus.RUNNING
    # what every git operation got from then on: a dirty flag, never a job
    assert app.work.signal(repo_id, reason="fs:HEAD") is None
    try:
        app._acquire_runtime()
        assert app.jobs.list_jobs(status=JobStatus.RUNNING) == []
        assert app.work.signal(repo_id, reason="fs:HEAD") is not None
    finally:
        app.shutdown()


def test_requeue_touches_only_running_jobs(db: Database) -> None:
    jobs = JobStore(db)
    done = jobs.enqueue("k", coalesce_key="a")
    jobs.claim_next()
    jobs.mark_succeeded(done.id)
    assert requeue_interrupted(db) == 0
    assert jobs.get(done.id).status is JobStatus.SUCCEEDED


# ---- not failures ----------------------------------------------------------------
def test_repo_deleted_before_its_sync_is_not_a_failure(
    tmp_path: Path, db: Database
) -> None:
    class Host:
        def invoke(self, *_a: object) -> dict[str, object]:
            raise AssertionError("no plugin may run on a deleted repo")

    plugins = PluginManager()
    plugins.register(PluginInfo(name="codegraph", command=("x",), enabled=True))
    plugins.set_host("codegraph", Host())
    gone = tmp_path / "temp_git_1"
    job = JobStore(db).enqueue(JOB_KIND_REPO_SYNC, payload=f'{{"path":"{gone}"}}')
    RepoSyncHandler(plugins=plugins)(job)


@pytest.mark.parametrize(
    ("output", "ok"),
    [
        ("[graphify watch] No code files found - nothing to rebuild.", True),
        ("Traceback: boom", False),
    ],
)
def test_graphify_repo_without_code_is_skipped_not_failed(
    tmp_path: Path, output: str, ok: bool
) -> None:
    class Runner:
        def run(self, argv: list[str], **_k: object) -> Any:
            return subprocess.CompletedProcess(argv, 1, output, "Nothing to update")

    plugin = GraphifyPlugin(
        binary=Path("/bin/graphify"),
        sync_state=MemoryPluginSyncStateStore(),
        runner=Runner(),
    )
    result = plugin.ensure_indexed(tmp_path)
    assert result.ok is ok
    assert result.outcome == ("skipped" if ok else "failed")


# ---- state across restarts and returns ---------------------------------------------
def test_synced_sha_survives_a_new_device_number(
    tmp_path: Path, db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.plugins import sync_state

    make_git_repo(tmp_path / "app")
    store = SqlitePluginSyncStateStore(db)
    key = "fp:1:500"
    monkeypatch.setattr(sync_state, "_identity_key", lambda _p: key)
    store.set_last_synced_sha(tmp_path / "app", "graphify", "old")
    key = "fp:2:500"  # the same folder after a restart of the Mac
    assert store.get_last_synced_sha(tmp_path / "app", "graphify") == "old"
    store.set_last_synced_sha(tmp_path / "app", "graphify", "new")
    assert len(db.fetchall("SELECT * FROM plugin_sync_state")) == 1
    key = "fp:2:1500"  # another folder
    assert store.get_last_synced_sha(tmp_path / "app", "graphify") is None
    key = "path:/x"
    assert store.get_last_synced_sha(tmp_path / "app", "graphify") is None


def test_repo_that_returns_to_its_path_is_synced(tmp_path: Path, db: Database) -> None:
    make_git_repo(tmp_path / "app")
    repos, jobs = RepoStore(db), JobStore(db)
    service = DiscoveryService(
        config=DiscoveryConfig(roots=(tmp_path,)),
        repos=repos,
        work=RepoWorkScheduler.with_system_clock(jobs, repos),
        watch=ManualGitStateWatch(),
    )
    (repo_id,) = service.reconcile()
    (tmp_path / "app").rename(tmp_path / ".away")
    (tmp_path / ".away" / ".git").rename(tmp_path / ".away" / "git-off")
    service.reconcile()
    assert repos.get(repo_id).status is RepoStatus.MISSING
    (tmp_path / ".away" / "git-off").rename(tmp_path / ".away" / ".git")
    (tmp_path / ".away").rename(tmp_path / "app")
    service.reconcile()
    (job,) = jobs.list_jobs(status=JobStatus.PENDING)
    assert '"reason":"returned"' in job.payload


# ---- the daemon itself ------------------------------------------------------------
@pytest.mark.parametrize(
    ("installed", "restored"),
    [
        ({"update"}, True),  # only the watch agent is gone: lost
        (set(), False),  # `workgraph uninstall` removed both
        ({"watch", "update"}, False),  # installed, maybe stopped on purpose
    ],
)
def test_update_restores_a_lost_watch_agent(
    installed: set[str],
    restored: bool,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(wg, "get_platform", lambda: SimpleNamespace(name="darwin"))
    monkeypatch.setattr(wg, "_daemon_label", lambda: "watch")
    monkeypatch.setattr(wg, "_update_daemon_label", lambda: "update")
    monkeypatch.setattr(wg, "launch_agent_installed", lambda label: label in installed)
    monkeypatch.setattr(
        wg, "install_launch_agent", lambda *a, **k: calls.append("install")
    )
    monkeypatch.setattr(wg, "start_daemon", lambda **k: calls.append("start"))
    _restore_watch_agent(AppConfig(), tmp_path / "config.toml")
    assert calls == (["install", "start"] if restored else [])
    assert ("installed and started again" in capsys.readouterr().out) is restored


def test_failed_restore_never_fails_the_update(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def boom(*_a: object, **_k: object) -> None:
        raise RuntimeError("no launchd")

    monkeypatch.setattr(wg, "get_platform", lambda: SimpleNamespace(name="darwin"))
    monkeypatch.setattr(wg, "launch_agent_installed", lambda label: "update" in label)
    monkeypatch.setattr(wg, "install_launch_agent", boom)
    _restore_watch_agent(AppConfig(), tmp_path / "config.toml")
    assert "could not be restored: no launchd" in capsys.readouterr().out
