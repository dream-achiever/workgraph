# SPDX-License-Identifier: Apache-2.0
"""Unit tests for repo.sync job handler wiring."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from workgraph.db import Database, Job, JobStatus, JobStore, Migrator
from workgraph.discovery.models import JOB_KIND_REPO_SYNC
from workgraph.jobs import RepoSyncError, RepoSyncHandler, register_repo_sync_handler
from workgraph.plugins import PluginInfo, PluginManager
from workgraph.plugins.codegraph import CODEGRAPH_PLUGIN_NAME
from workgraph.plugins.graphify import (
    GRAPHIFY_GRAPH_JSON,
    GRAPHIFY_OUT_DIR,
    GRAPHIFY_PLUGIN_NAME,
    GraphifyPlugin,
)
from workgraph.plugins.sync_state import MemoryPluginSyncStateStore
from workgraph.workers import DictJobHandlers, WorkerPool


class FakeHost:
    """PluginHost that returns a canned sequence of results."""

    def __init__(self, results: list[dict[str, object]]) -> None:
        self.results = list(results)
        self.calls: list[tuple[str, str, dict[str, object]]] = []

    def invoke(
        self,
        plugin: PluginInfo,
        operation: str,
        payload: dict[str, object],
    ) -> dict[str, object]:
        self.calls.append((plugin.name, operation, payload))
        if not self.results:
            return {"ok": True, "plugin": plugin.name, "operation": operation}
        return self.results.pop(0)


class GraphifyFakeRunner:
    """Records graphify argv; answers git rev-parse; optional fail-then-ok."""

    def __init__(
        self,
        *,
        head_sha: str = "deadbeef",
        fail_first_n: int = 0,
    ) -> None:
        self.head_sha = head_sha
        self.fail_remaining = fail_first_n
        self.graphify_calls: list[list[str]] = []

    def run(
        self,
        argv: Sequence[str],
        *,
        timeout: float,
        cwd: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del cwd
        args = list(argv)
        if "rev-parse" in args:
            return subprocess.CompletedProcess(
                args=args, returncode=0, stdout=f"{self.head_sha}\n", stderr=""
            )
        self.graphify_calls.append(args)
        code = 1 if self.fail_remaining > 0 else 0
        if self.fail_remaining > 0:
            self.fail_remaining -= 1
        return subprocess.CompletedProcess(
            args=args, returncode=code, stdout="", stderr="boom" if code else "ok"
        )


def _job(path: Path, *, job_id: str = "j1") -> Job:
    return Job(
        id=job_id,
        kind=JOB_KIND_REPO_SYNC,
        payload=json.dumps({"repo_id": "r1", "path": str(path), "reason": "test"}),
        status=JobStatus.RUNNING,
        attempts=1,
        max_attempts=3,
        coalesce_key="repo-sync:r1",
        not_before="2026-01-01T00:00:00+00:00",
        created_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:00:00+00:00",
        last_error=None,
    )


def _mgr_with(
    *pairs: tuple[PluginInfo, FakeHost | GraphifyPlugin],
) -> PluginManager:
    mgr = PluginManager()
    for info, host in pairs:
        mgr.register(info)
        mgr.set_host(info.name, host)
    return mgr


def test_both_succeed(tmp_path: Path) -> None:
    cg = FakeHost([{"ok": True, "plugin": "codegraph", "outcome": "updated"}])
    gy = FakeHost([{"ok": True, "plugin": "graphify", "outcome": "extracted"}])
    mgr = _mgr_with(
        (PluginInfo(name="codegraph", command=("c",), enabled=True), cg),
        (PluginInfo(name="graphify", command=("g",), enabled=True), gy),
    )
    RepoSyncHandler(plugins=mgr)(_job(tmp_path))
    assert len(cg.calls) == 1
    assert len(gy.calls) == 1


def test_one_fails_aggregates(tmp_path: Path) -> None:
    cg = FakeHost([{"ok": True, "plugin": "codegraph"}])
    gy = FakeHost(
        [
            {
                "ok": False,
                "plugin": "graphify",
                "exit_code": 2,
                "stderr": "nope",
                "error": "graphify exited with 2",
            }
        ]
    )
    mgr = _mgr_with(
        (PluginInfo(name="codegraph", command=("c",), enabled=True), cg),
        (PluginInfo(name="graphify", command=("g",), enabled=True), gy),
    )
    with pytest.raises(RepoSyncError) as excinfo:
        RepoSyncHandler(plugins=mgr)(_job(tmp_path))
    detail = excinfo.value.details
    assert detail["failed"] == ["graphify"]
    assert any(p["name"] == "codegraph" and p["ok"] for p in detail["plugins"])
    err_json = json.loads(excinfo.value.to_job_error())
    assert err_json["plugins"][1]["stderr"] == "nope"


def test_both_fail(tmp_path: Path) -> None:
    cg = FakeHost([{"ok": False, "plugin": "codegraph", "error": "a"}])
    gy = FakeHost([{"ok": False, "plugin": "graphify", "error": "b"}])
    mgr = _mgr_with(
        (PluginInfo(name="codegraph", command=("c",), enabled=True), cg),
        (PluginInfo(name="graphify", command=("g",), enabled=True), gy),
    )
    with pytest.raises(RepoSyncError) as excinfo:
        RepoSyncHandler(plugins=mgr)(_job(tmp_path))
    assert set(excinfo.value.details["failed"]) == {"codegraph", "graphify"}


def test_disabled_plugin_skipped(tmp_path: Path) -> None:
    cg = FakeHost([{"ok": True}])
    gy = FakeHost([{"ok": False, "error": "should not run"}])
    mgr = PluginManager()
    mgr.register(PluginInfo(name="codegraph", command=("c",), enabled=True))
    mgr.register(PluginInfo(name="graphify", command=("g",), enabled=False))
    mgr.set_host("codegraph", cg)
    mgr.set_host("graphify", gy)
    RepoSyncHandler(plugins=mgr)(_job(tmp_path))
    assert len(cg.calls) == 1
    assert len(gy.calls) == 0


def test_enabled_without_host_fails(tmp_path: Path) -> None:
    mgr = PluginManager()
    mgr.register(PluginInfo(name="codegraph", command=("c",), enabled=True))
    with pytest.raises(RepoSyncError) as excinfo:
        RepoSyncHandler(plugins=mgr)(_job(tmp_path))
    assert "no host" in str(excinfo.value)


def test_plugin_exception_isolates_other_plugins(tmp_path: Path) -> None:
    """A raising plugin must not prevent later plugins from running."""

    class BoomHost:
        def invoke(
            self,
            plugin: PluginInfo,
            operation: str,
            payload: dict[str, object],
        ) -> dict[str, object]:
            raise RuntimeError("simulated plugin crash")

    gy = FakeHost([{"ok": True, "plugin": "graphify", "outcome": "updated"}])
    mgr = _mgr_with(
        (PluginInfo(name="codegraph", command=("c",), enabled=True), BoomHost()),
        (PluginInfo(name="graphify", command=("g",), enabled=True), gy),
    )
    with pytest.raises(RepoSyncError) as excinfo:
        RepoSyncHandler(plugins=mgr)(_job(tmp_path))
    assert "codegraph" in excinfo.value.details["failed"]
    assert len(gy.calls) == 1
    assert any(
        p["name"] == "graphify" and p["ok"] for p in excinfo.value.details["plugins"]
    )


def test_retry_after_graphify_fail_does_not_skip_graphify(
    tmp_path: Path,
) -> None:
    """Partial failure retry: CodeGraph re-runs (cheap); Graphify must retry.

    Graphify must not be skipped after a failed attempt (SHA not recorded).
    """
    state = MemoryPluginSyncStateStore()
    runner = GraphifyFakeRunner(fail_first_n=1)
    gy_plugin = GraphifyPlugin(
        binary=tmp_path / "fake-gy",
        sync_state=state,
        runner=runner,
        git_binary=tmp_path / "fake-git",
    )
    (tmp_path / "fake-gy").write_text("#!/bin/sh\n", encoding="utf-8")
    (tmp_path / "fake-gy").chmod(0o755)

    # Pretend already indexed so path is "update" not "extract"
    out = tmp_path / GRAPHIFY_OUT_DIR
    out.mkdir()
    (out / GRAPHIFY_GRAPH_JSON).write_text("{}", encoding="utf-8")

    cg = FakeHost(
        [
            {"ok": True, "plugin": "codegraph"},
            {"ok": True, "plugin": "codegraph"},
            {"ok": True, "plugin": "codegraph"},
        ]
    )
    mgr = PluginManager()
    mgr.register(PluginInfo(name=CODEGRAPH_PLUGIN_NAME, command=("c",), enabled=True))
    mgr.register(PluginInfo(name=GRAPHIFY_PLUGIN_NAME, command=("g",), enabled=True))
    mgr.set_host(CODEGRAPH_PLUGIN_NAME, cg)
    mgr.set_host(GRAPHIFY_PLUGIN_NAME, gy_plugin)

    handler = RepoSyncHandler(plugins=mgr)
    job = _job(tmp_path)

    with pytest.raises(RepoSyncError):
        handler(job)
    assert len(cg.calls) == 1
    assert len(runner.graphify_calls) == 1
    assert runner.graphify_calls[0][1] == "update"
    assert state.get_last_synced_sha(tmp_path, GRAPHIFY_PLUGIN_NAME) is None

    # Retry: CodeGraph invoked again; Graphify update re-fires (not skipped)
    handler(job)
    assert len(cg.calls) == 2
    assert len(runner.graphify_calls) == 2
    assert runner.graphify_calls[1][1] == "update"
    assert state.get_last_synced_sha(tmp_path, GRAPHIFY_PLUGIN_NAME) == "deadbeef"

    # Third run: Graphify skip-gate — no further update subprocess
    handler(job)
    assert len(cg.calls) == 3
    assert len(runner.graphify_calls) == 2


def test_worker_stores_json_last_error(tmp_path: Path) -> None:
    db = Database(tmp_path / "t.sqlite3")
    Migrator(db).migrate()
    store = JobStore(db)
    gy = FakeHost(
        [
            {
                "ok": False,
                "plugin": "graphify",
                "exit_code": 9,
                "stderr": "x",
                "error": "e",
            }
        ]
    )
    mgr = _mgr_with(
        (PluginInfo(name="graphify", command=("g",), enabled=True), gy),
    )
    handlers = DictJobHandlers()
    register_repo_sync_handler(handlers, plugins=mgr)
    pool = WorkerPool(store=store, handlers=handlers, max_workers=1)
    job = store.enqueue(
        JOB_KIND_REPO_SYNC,
        payload=json.dumps({"path": str(tmp_path)}),
        max_attempts=1,
    )
    pool.poll_once()
    import time

    deadline = time.time() + 2
    while store.get(job.id).status == JobStatus.RUNNING and time.time() < deadline:
        time.sleep(0.01)
    pool.shutdown(wait=True)
    failed = store.get(job.id)
    assert failed.status == JobStatus.FAILED
    payload = json.loads(failed.last_error or "{}")
    assert payload["failed"] == ["graphify"]
    assert payload["plugins"][0]["exit_code"] == 9
    db.close()
