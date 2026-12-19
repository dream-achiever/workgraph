# SPDX-License-Identifier: Apache-2.0
"""Production-hardening E2E: discovery → watch → sync → restart → multi-repo.

Verifies filesystem state (indexes, locks, sockets), not logs alone.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

from helpers_tools import requires_codegraph_and_graphify
from workgraph.config import AppConfig, DiscoveryConfig, PluginConfig
from workgraph.db import JobStatus
from workgraph.discovery import ManualGitStateWatch, WatchdogGitStateWatch
from workgraph.discovery.models import JOB_KIND_REPO_SYNC, RepoStatus
from workgraph.instance import lock_path_for
from workgraph.ipc import ipc_path_for
from workgraph.plugins import PluginInfo, PluginManager
from workgraph.watch import build_watch_app, prepare_watch_app


def _git_env() -> dict[str, str]:
    """The developer's global/system git config stays out of test repos: a
    ``trace2.eventtarget`` (e.g. an AI-authorship daemon) writes
    ``refs/notes/*`` into the repo seconds after a commit, which the watcher
    sees as a git change and syncs again, racing the mtime asserts."""
    return {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env=_git_env(),
    )


def _real_repo(
    path: Path, *, body: str = "def hello() -> int:\n    return 1\n"
) -> Path:
    path.mkdir(parents=True)
    _git(path, "init")
    _git(path, "config", "user.email", "e2e@test")
    _git(path, "config", "user.name", "e2e")
    (path / "mod.py").write_text(body, encoding="utf-8")
    _git(path, "add", "mod.py")
    _git(path, "commit", "-m", "init")
    return path


def _wait_until(
    predicate: object, *, timeout: float = 120.0, interval: float = 0.2
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if callable(predicate) and predicate():
            return
        time.sleep(interval)
    raise AssertionError(f"condition not met within {timeout}s")


def _succeeded_syncs(app: object) -> list[object]:
    return [
        j
        for j in app.jobs.list_jobs(status=JobStatus.SUCCEEDED)  # type: ignore[attr-defined]
        if j.kind == JOB_KIND_REPO_SYNC
    ]


def _sync_quiet(app: object) -> bool:
    """No repo sync queued or running and no repo marked dirty (a dirty repo
    gets a follow-up sync when its running one ends)."""
    busy = [
        j
        for s in (JobStatus.PENDING, JobStatus.RUNNING)
        for j in app.jobs.list_jobs(status=s)  # type: ignore[attr-defined]
        if j.kind == JOB_KIND_REPO_SYNC
    ]
    return not busy and not any(r.dirty for r in app.repos.list_repos())  # type: ignore[attr-defined]


@requires_codegraph_and_graphify
def test_production_lifecycle_multi_repo_restart_and_isolation(
    tmp_path: Path,
) -> None:
    """Full product path: discover → indexes → commit → only changed syncs → restart."""
    root = tmp_path / "src"
    repo_a = _real_repo(root / "a", body="def a() -> int:\n    return 1\n")
    repo_b = _real_repo(root / "b", body="def b() -> int:\n    return 1\n")
    data = tmp_path / "data"
    config = AppConfig(
        data_dir=data,
        discovery=DiscoveryConfig(
            roots=(root,),
            debounce_ms=80,
            rescan_seconds=3600,
        ),
        plugins=(
            PluginConfig(name="codegraph", command=("codegraph",), enabled=True),
            PluginConfig(name="graphify", command=("graphify",), enabled=True),
        ),
    )

    app = prepare_watch_app(
        config=config,
        database_path=data / "db.sqlite3",
        configure_logs=True,
    )
    assert isinstance(app.discovery.watch, WatchdogGitStateWatch)

    thread = threading.Thread(
        target=lambda: app.run(install_signals=False),
        name="prod-e2e",
        daemon=True,
    )
    thread.start()
    try:
        _wait_until(
            lambda: lock_path_for(data).is_file() and ipc_path_for(data).exists()
        )
        _wait_until(
            lambda: (
                (repo_a / ".codegraph" / "codegraph.db").is_file()
                and (repo_a / "graphify-out" / "graph.json").is_file()
                and (repo_b / ".codegraph" / "codegraph.db").is_file()
                and (repo_b / "graphify-out" / "graph.json").is_file()
            )
        )
        assert len(app.discovery.watch._watches) >= 2  # type: ignore[attr-defined]
        active = app.repos.list_repos(status=RepoStatus.ACTIVE)
        assert {r.path.resolve() for r in active} >= {
            repo_a.resolve(),
            repo_b.resolve(),
        }

        # Index files appear on the first sync; a follow-up may still rewrite them.
        _wait_until(lambda: _sync_quiet(app))
        cg_a = repo_a / ".codegraph" / "codegraph.db"
        gf_a = repo_a / "graphify-out" / "graph.json"
        cg_b = repo_b / ".codegraph" / "codegraph.db"
        gf_b = repo_b / "graphify-out" / "graph.json"
        mt_a_cg, mt_a_gf = cg_a.stat().st_mtime, gf_a.stat().st_mtime
        mt_b_cg, mt_b_gf = cg_b.stat().st_mtime, gf_b.stat().st_mtime
        before = len(_succeeded_syncs(app))

        # Branch switch / commit on A only.
        (repo_a / "mod.py").write_text(
            "def a() -> int:\n    return 2\n", encoding="utf-8"
        )
        _git(repo_a, "add", "mod.py")
        _git(repo_a, "commit", "-m", "bump-a")

        _wait_until(lambda: len(_succeeded_syncs(app)) > before)
        _wait_until(
            lambda: cg_a.stat().st_mtime > mt_a_cg or gf_a.stat().st_mtime > mt_a_gf
        )
        assert cg_b.stat().st_mtime == mt_b_cg
        assert gf_b.stat().st_mtime == mt_b_gf

        # New repo C discovered via rescan.
        repo_c = _real_repo(root / "c", body="def c() -> int:\n    return 1\n")
        app.discovery.reconcile()
        _wait_until(
            lambda: (
                (repo_c / ".codegraph" / "codegraph.db").is_file()
                and (repo_c / "graphify-out" / "graph.json").is_file()
            )
        )

        # Remove B from disk → mark missing + unwatch.
        shutil.rmtree(repo_b)
        app.discovery.reconcile()
        statuses = {r.path.resolve(): r.status for r in app.repos.list_repos()}
        # path may still be recorded as missing
        missing = [
            r
            for r in app.repos.list_repos(status=RepoStatus.MISSING)
            if "b" in str(r.path)
        ]
        assert missing, f"expected repo b missing; statuses={statuses}"
    finally:
        app.request_stop()
        thread.join(timeout=30)
        assert not thread.is_alive()

    assert not lock_path_for(data).exists()
    assert not ipc_path_for(data).exists()

    # Restart restores watchers and continues syncing.
    app2 = prepare_watch_app(
        config=config,
        database_path=data / "db.sqlite3",
        configure_logs=True,
    )
    thread2 = threading.Thread(
        target=lambda: app2.run(install_signals=False),
        name="prod-e2e-2",
        daemon=True,
    )
    thread2.start()
    try:
        _wait_until(
            lambda: lock_path_for(data).is_file() and ipc_path_for(data).exists()
        )
        _wait_until(lambda: len(app2.discovery.watch._watches) >= 2)  # type: ignore[attr-defined]
        cg_a2 = repo_a / ".codegraph" / "codegraph.db"
        mt = cg_a2.stat().st_mtime
        before2 = len(_succeeded_syncs(app2))
        (repo_a / "mod.py").write_text(
            "def a() -> int:\n    return 3\n", encoding="utf-8"
        )
        _git(repo_a, "add", "mod.py")
        _git(repo_a, "commit", "-m", "bump-a-after-restart")
        _wait_until(lambda: len(_succeeded_syncs(app2)) > before2)
        _wait_until(lambda: cg_a2.stat().st_mtime >= mt)
    finally:
        app2.request_stop()
        thread2.join(timeout=30)
        assert not thread2.is_alive()
    assert not lock_path_for(data).exists()


@requires_codegraph_and_graphify
def test_plugin_crash_does_not_stop_scheduler_or_watcher(tmp_path: Path) -> None:
    """Broken plugin fails the job; discovery/scheduler/IPC keep working."""
    root = tmp_path / "src"
    make = root / "app"
    make.mkdir(parents=True)
    (make / ".git").mkdir()
    (make / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (make / ".git" / "refs" / "heads").mkdir(parents=True)
    (make / ".git" / "refs" / "heads" / "main").write_text(
        "0" * 40 + "\n", encoding="utf-8"
    )
    (make / ".git" / "objects").mkdir()

    class BoomHost:
        def invoke(
            self,
            plugin: PluginInfo,
            operation: str,
            payload: dict[str, object],
        ) -> dict[str, object]:
            raise RuntimeError("boom")

    class OkHost:
        def invoke(
            self,
            plugin: PluginInfo,
            operation: str,
            payload: dict[str, object],
        ) -> dict[str, object]:
            return {"ok": True, "plugin": plugin.name, "operation": operation}

    data = tmp_path / "data"
    config = AppConfig(
        data_dir=data,
        discovery=DiscoveryConfig(roots=(root,), debounce_ms=0, rescan_seconds=3600),
        plugins=(
            PluginConfig(name="codegraph", command=("codegraph",), enabled=True),
            PluginConfig(name="graphify", command=("graphify",), enabled=True),
        ),
    )
    watch = ManualGitStateWatch()
    app = build_watch_app(
        config=config,
        database_path=data / "db.sqlite3",
        git_watch=watch,
        configure_logs=False,
    )
    mgr = app.container.resolve(PluginManager)
    mgr.set_host("codegraph", BoomHost())
    mgr.set_host("graphify", OkHost())

    thread = threading.Thread(
        target=lambda: app.run(install_signals=False),
        daemon=True,
    )
    thread.start()
    try:
        _wait_until(lambda: lock_path_for(data).is_file(), timeout=10)
        # Force a sync via signal after discovery.
        _wait_until(
            lambda: bool(app.repos.list_repos(status=RepoStatus.ACTIVE)),
            timeout=10,
        )
        repo_id = app.repos.list_repos(status=RepoStatus.ACTIVE)[0].id
        app.work.signal(repo_id, reason="test-crash", immediate=True)
        _wait_until(
            lambda: (
                bool(app.jobs.list_jobs(status=JobStatus.FAILED))
                or any(
                    j.status == JobStatus.PENDING and j.attempts > 0
                    for j in app.jobs.list_jobs()
                )
            ),
            timeout=15,
        )
        # Daemon still healthy: lock + IPC + watches.
        assert lock_path_for(data).is_file()
        assert ipc_path_for(data).exists()
        app.discovery.reconcile()
        assert app.repos.list_repos(status=RepoStatus.ACTIVE)
    finally:
        app.request_stop()
        thread.join(timeout=15)


def test_watchdog_callback_exception_is_swallowed(tmp_path: Path) -> None:
    """Observer thread must survive a raising change callback."""
    from helpers_discovery import make_git_repo

    repo = make_git_repo(tmp_path / "r")
    watch = WatchdogGitStateWatch()
    calls = {"n": 0}

    def boom(repo_id: str, rel: str) -> None:
        calls["n"] += 1
        raise RuntimeError("callback boom")

    try:
        watch.watch("r1", repo.git_dir, boom)
        # Touch HEAD to fire an event.
        (repo.git_dir / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        _wait_until(lambda: calls["n"] >= 1, timeout=5)
        # Second event still delivered → observer alive.
        (repo.git_dir / "HEAD").write_text("ref: refs/heads/other\n", encoding="utf-8")
        _wait_until(lambda: calls["n"] >= 2, timeout=5)
    finally:
        watch.close()


def test_test_repos_ignore_the_developers_global_git_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A global config that writes into the repo after a commit (like an
    AI-authorship daemon writing refs/notes/ai) must not reach test repos."""
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    post_commit = hooks / "post-commit"
    post_commit.write_text(
        "#!/bin/sh\ngit update-ref refs/notes/ai HEAD\n", encoding="utf-8"
    )
    post_commit.chmod(0o755)
    global_config = tmp_path / "gitconfig"
    global_config.write_text(f"[core]\n\thooksPath = {hooks}\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(global_config))

    repo = _real_repo(tmp_path / "r")

    refs = subprocess.run(
        ["git", "-C", str(repo), "for-each-ref", "refs/notes"],
        capture_output=True,
        text=True,
        check=True,
        env=_git_env(),
    ).stdout
    assert refs == ""


def test_sync_quiet_waits_for_queued_running_and_dirty_syncs() -> None:
    from types import SimpleNamespace

    def app(*, pending: int = 0, running: int = 0, dirty: bool = False) -> object:
        sync = SimpleNamespace(kind=JOB_KIND_REPO_SYNC)
        other = SimpleNamespace(kind="correlate")
        by_status = {
            JobStatus.PENDING: [sync] * pending + [other],
            JobStatus.RUNNING: [sync] * running + [other],
        }
        return SimpleNamespace(
            jobs=SimpleNamespace(list_jobs=lambda status: by_status[status]),
            repos=SimpleNamespace(
                list_repos=lambda: [SimpleNamespace(dirty=False)]
                + ([SimpleNamespace(dirty=True)] if dirty else [])
            ),
        )

    assert _sync_quiet(app())  # other job kinds do not count
    assert not _sync_quiet(app(pending=1))
    assert not _sync_quiet(app(running=1))
    assert not _sync_quiet(app(dirty=True))
