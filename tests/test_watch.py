# SPDX-License-Identifier: Apache-2.0
"""Tests for WatchApp composition (mocked plugins)."""

from __future__ import annotations

import json
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from helpers_discovery import make_git_repo
from workgraph.config import AppConfig, DiscoveryConfig
from workgraph.db import JobStatus
from workgraph.discovery import ManualGitStateWatch, RepoStatus
from workgraph.platform import Clock
from workgraph.plugins import PluginInfo, PluginManager
from workgraph.watch import WatchApp, build_watch_app


class FakeClock(Clock):
    def __init__(self, start: datetime) -> None:
        self._now = start

    def now(self) -> datetime:
        return self._now

    def monotonic(self) -> float:
        return self._now.timestamp()

    def advance(self, delta: timedelta) -> None:
        self._now = self._now + delta


class FakeHost:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def invoke(
        self,
        plugin: PluginInfo,
        operation: str,
        payload: dict[str, object],
    ) -> dict[str, object]:
        self.calls.append({"plugin": plugin.name, "op": operation, **payload})
        return {
            "ok": True,
            "plugin": plugin.name,
            "operation": operation,
            "outcome": "updated",
        }


def _wire_fake_plugins(app: WatchApp) -> tuple[FakeHost, FakeHost]:
    mgr = app.container.resolve(PluginManager)
    cg = FakeHost()
    gy = FakeHost()
    for name, host in (("codegraph", cg), ("graphify", gy)):
        try:
            mgr.get(name)
        except KeyError:
            mgr.register(PluginInfo(name=name, command=(name,), enabled=True))
        else:
            mgr.enable(name)
        mgr.set_host(name, host)
    return cg, gy


def test_run_once_syncs_discovered_repos(tmp_path: Path) -> None:
    root = tmp_path / "src"
    make_git_repo(root / "app")
    config = AppConfig(
        data_dir=tmp_path / "data",
        discovery=DiscoveryConfig(roots=(root,), debounce_ms=0, rescan_seconds=60),
    )
    app = build_watch_app(
        config=config,
        database_path=tmp_path / "data" / "db.sqlite3",
        git_watch=ManualGitStateWatch(),
        configure_logs=False,
    )
    cg, gy = _wire_fake_plugins(app)
    assert app.run_once(timeout_seconds=10) == 0
    assert len(cg.calls) == 1
    assert len(gy.calls) == 1
    assert Path(str(cg.calls[0]["path"])).name == "app"


def test_rescan_seconds_via_poll(tmp_path: Path) -> None:
    """``rescan_seconds`` fires through WatchApp's discovery + FakeClock."""
    root = tmp_path / "src"
    root.mkdir()
    clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))
    config = AppConfig(
        data_dir=tmp_path / "data",
        discovery=DiscoveryConfig(
            roots=(root,),
            debounce_ms=0,
            rescan_seconds=5,
        ),
    )
    app = build_watch_app(
        config=config,
        database_path=tmp_path / "data" / "db.sqlite3",
        git_watch=ManualGitStateWatch(),
        clock=clock,
        configure_logs=False,
    )
    _wire_fake_plugins(app)
    app.discovery.start()
    assert app.repos.list_repos() == []
    make_git_repo(root / "late")
    clock.advance(timedelta(seconds=5))
    fired = app.discovery.poll(clock.now())
    assert "discovery.rescan" in fired
    assert len(app.repos.list_repos(status=RepoStatus.ACTIVE)) == 1
    app.shutdown(wait_workers=False)


def test_run_loop_stops_cleanly(tmp_path: Path) -> None:
    root = tmp_path / "src"
    root.mkdir()
    config = AppConfig(
        data_dir=tmp_path / "data",
        discovery=DiscoveryConfig(roots=(root,), rescan_seconds=60),
    )
    app = build_watch_app(
        config=config,
        database_path=tmp_path / "data" / "db.sqlite3",
        git_watch=ManualGitStateWatch(),
        configure_logs=False,
    )
    _wire_fake_plugins(app)

    thread = threading.Thread(
        target=lambda: app.run(install_signals=False),
        name="watch-test",
        daemon=True,
    )
    thread.start()
    time.sleep(0.2)
    app.request_stop()
    thread.join(timeout=5)
    assert not thread.is_alive()


def test_startup_resignals_all_active_repos_on_restart(tmp_path: Path) -> None:
    """R33 regression (docs/architecture/investigations/investigation-035): a repo
    whose HEAD drifted entirely while the daemon was down (no live FS event ever seen)
    must still get a resync job when ``_startup()`` runs again on restart.

    Drives through ``WatchApp._startup()`` (not ``DiscoveryService`` directly)
    since that's where the fix lives — two ``WatchApp`` instances share one
    on-disk DB via ``database_path``, mirroring the investigation's two
    ``DiscoveryService`` instances sharing one SQLite DB across a simulated
    restart.

    Also covers coalescing safety: a repo that ``reconcile()`` itself just
    signaled as newly-discovered on this same restart (``app2``'s directory
    only appears during "downtime") must end up with exactly one pending
    job, not two, after the unconditional restart loop runs right after it.
    """
    root = tmp_path / "src"
    repo = make_git_repo(root / "app")
    ref_file = repo.git_dir / "refs" / "heads" / "main"
    db_path = tmp_path / "data" / "db.sqlite3"
    config = AppConfig(
        data_dir=tmp_path / "data",
        discovery=DiscoveryConfig(roots=(root,), debounce_ms=0, rescan_seconds=60),
    )

    # --- Session 1: initial startup, discovers + syncs "app".
    app1 = build_watch_app(
        config=config,
        database_path=db_path,
        git_watch=ManualGitStateWatch(),
        configure_logs=False,
    )
    _wire_fake_plugins(app1)
    assert app1.run_once(timeout_seconds=10) == 0
    repo_id = app1.repos.list_repos()[0].id
    # run_once already shut app1 down; the read above reopened a connection.
    # Close it, or Python 3.15 reports it unclosed during a later test.
    app1.database.close()

    # --- Downtime: HEAD moves with no workgraph API involved; a second repo
    # also appears under the same root (e.g. freshly cloned while down).
    ref_file.write_text(("f" * 40) + "\n", encoding="utf-8")
    make_git_repo(root / "app2")

    # --- Session 2: restart. New WatchApp instance, same on-disk DB.
    app2 = build_watch_app(
        config=config,
        database_path=db_path,
        git_watch=ManualGitStateWatch(),
        configure_logs=False,
    )
    app2._startup()

    pending = app2.jobs.list_jobs(status=JobStatus.PENDING)
    by_repo = {json.loads(j.payload)["repo_id"]: json.loads(j.payload) for j in pending}
    assert len(pending) == 2  # one per active repo — not doubled for app2
    assert by_repo[repo_id]["reason"] == "restart"  # drifted repo now caught
    repo2_id = next(rid for rid in by_repo if rid != repo_id)
    assert by_repo[repo2_id]["reason"] == "restart"  # coalesced over "discovered"

    app2.shutdown(wait_workers=False)


def test_git_change_dispatches_job(tmp_path: Path) -> None:
    root = tmp_path / "src"
    make_git_repo(root / "app")
    config = AppConfig(
        data_dir=tmp_path / "data",
        discovery=DiscoveryConfig(roots=(root,), debounce_ms=0, rescan_seconds=60),
    )
    watch = ManualGitStateWatch()
    app = build_watch_app(
        config=config,
        database_path=tmp_path / "data" / "db.sqlite3",
        git_watch=watch,
        configure_logs=False,
    )
    cg, gy = _wire_fake_plugins(app)
    app.discovery.start()
    app.pool.start()
    # Drain discovery-triggered sync first
    for _ in range(40):
        app.pool.poll_once()
        time.sleep(0.01)
    cg.calls.clear()
    gy.calls.clear()

    repo_id = app.repos.list_repos()[0].id
    watch.emit(repo_id, "HEAD")
    for _ in range(40):
        app.pool.poll_once()
        time.sleep(0.02)
        if cg.calls and gy.calls:
            break
    assert cg.calls and gy.calls
    jobs = [
        j
        for j in app.jobs.list_jobs(status=JobStatus.SUCCEEDED)
        if json.loads(j.payload).get("reason", "").startswith("fs:")
    ]
    assert jobs
    app.shutdown()
