# SPDX-License-Identifier: Apache-2.0
"""Unit tests for the Graphify plugin (subprocess mocked)."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from workgraph.events import EventBus
from workgraph.plugins import PluginInfo, PluginManager
from workgraph.plugins.graphify import (
    GRAPHIFY_GRAPH_JSON,
    GRAPHIFY_OUT_DIR,
    GRAPHIFY_PLUGIN_NAME,
    GraphifyPlugin,
    attach_graphify_plugin,
    has_graphify_index,
    should_skip_graphify_update,
)
from workgraph.plugins.resolve import ToolNotFoundError
from workgraph.plugins.result import (
    EVENT_PLUGIN_FINISHED,
    EVENT_PLUGIN_SKIPPED,
    EVENT_PLUGIN_STARTED,
    OUTCOME_EXTRACTED,
    OUTCOME_SKIPPED,
    OUTCOME_UPDATED,
)
from workgraph.plugins.sync_state import MemoryPluginSyncStateStore


class FakeRunner:
    """Canned runner: answers git rev-parse; records graphify argv."""

    def __init__(
        self,
        *,
        head_sha: str | None = "aaa111",
        returncode: int = 0,
        raise_timeout: bool = False,
        raise_oserror: bool = False,
        git_returncode: int = 0,
        git_oserror: bool = False,
    ) -> None:
        self.head_sha = head_sha
        self.returncode = returncode
        self.raise_timeout = raise_timeout
        self.raise_oserror = raise_oserror
        self.git_returncode = git_returncode
        self.git_oserror = git_oserror
        self.graphify_calls: list[list[str]] = []
        self.git_calls: list[list[str]] = []
        self.cwds: list[Path | None] = []

    def run(
        self,
        argv: Sequence[str],
        *,
        timeout: float,
        cwd: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        args = list(argv)
        self.cwds.append(cwd)
        if "rev-parse" in args:
            self.git_calls.append(args)
            if self.git_oserror:
                raise OSError("git gone")
            return subprocess.CompletedProcess(
                args=args,
                returncode=self.git_returncode,
                stdout=f"{self.head_sha}\n" if self.head_sha else "",
                stderr="err",
            )
        self.graphify_calls.append(args)
        if self.raise_timeout:
            raise subprocess.TimeoutExpired(cmd=args, timeout=timeout)
        if self.raise_oserror:
            raise OSError("exec format error")
        return subprocess.CompletedProcess(
            args=args,
            returncode=self.returncode,
            stdout="ok",
            stderr="",
        )


def _mark_indexed(repo: Path) -> None:
    out = repo / GRAPHIFY_OUT_DIR
    out.mkdir(parents=True, exist_ok=True)
    (out / GRAPHIFY_GRAPH_JSON).write_text("{}", encoding="utf-8")


def _plugin(
    tmp_path: Path,
    runner: FakeRunner,
    *,
    bus: EventBus | None = None,
    state: MemoryPluginSyncStateStore | None = None,
) -> GraphifyPlugin:
    binary = tmp_path / "fake-graphify"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    binary.chmod(0o755)
    return GraphifyPlugin(
        binary=binary,
        sync_state=state or MemoryPluginSyncStateStore(),
        timeout_seconds=30.0,
        bus=bus,
        runner=runner,
        git_binary=tmp_path / "fake-git",
    )


def test_should_skip_pure() -> None:
    assert (
        should_skip_graphify_update(indexed=True, head_sha="a", last_synced_sha="a")
        is True
    )
    assert (
        should_skip_graphify_update(indexed=True, head_sha="a", last_synced_sha="b")
        is False
    )
    assert (
        should_skip_graphify_update(indexed=True, head_sha="a", last_synced_sha=None)
        is False
    )
    assert (
        should_skip_graphify_update(indexed=False, head_sha="a", last_synced_sha="a")
        is False
    )
    assert (
        should_skip_graphify_update(indexed=True, head_sha=None, last_synced_sha="a")
        is False
    )


def test_has_index_requires_graph_json(tmp_path: Path) -> None:
    assert has_graphify_index(tmp_path) is False
    (tmp_path / GRAPHIFY_OUT_DIR).mkdir()
    assert has_graphify_index(tmp_path) is False
    (tmp_path / GRAPHIFY_OUT_DIR / GRAPHIFY_GRAPH_JSON).write_text(
        "{}", encoding="utf-8"
    )
    assert has_graphify_index(tmp_path) is True


def test_extract_when_missing_index(tmp_path: Path) -> None:
    """First index uses `update`, not `extract` (Investigation 019 Step 3):
    `extract` hard-fails without an LLM key whenever a doc/paper/image file
    is present; `update` is AST-only unconditionally and bootstraps a fresh
    graph just as well. `OUTCOME_EXTRACTED` is kept as the outcome label —
    this is still semantically "first index of this repo", just implemented
    via the `update` CLI verb.
    """
    runner = FakeRunner()
    state = MemoryPluginSyncStateStore()
    plugin = _plugin(tmp_path, runner, state=state)
    result = plugin.ensure_indexed(tmp_path)
    assert result.ok is True
    assert result.outcome == OUTCOME_EXTRACTED
    assert runner.graphify_calls[0][1:] == ["update", str(tmp_path.resolve())]
    assert state.get_last_synced_sha(tmp_path, GRAPHIFY_PLUGIN_NAME) == "aaa111"


def test_every_subprocess_call_passes_target_repo_as_cwd(tmp_path: Path) -> None:
    """R19: every Graphify/git invocation must run with cwd=repo_path.

    ``SubprocessRunner.run()`` used to omit ``cwd=`` entirely, so
    ``built_at_commit`` reflected the *caller's* cwd (e.g. the daemon's
    ``data_dir``, never a git repo) rather than the repo actually being
    synced. Every recorded call's cwd must equal the resolved target repo.
    """
    runner = FakeRunner()
    state = MemoryPluginSyncStateStore()
    plugin = _plugin(tmp_path, runner, state=state)
    result = plugin.ensure_indexed(tmp_path)
    assert result.ok is True
    assert runner.cwds
    assert all(cwd == tmp_path.resolve() for cwd in runner.cwds)


def test_update_when_head_moved(tmp_path: Path) -> None:
    _mark_indexed(tmp_path)
    state = MemoryPluginSyncStateStore()
    state.set_last_synced_sha(tmp_path, GRAPHIFY_PLUGIN_NAME, "oldsha")
    runner = FakeRunner(head_sha="newsha")
    plugin = _plugin(tmp_path, runner, state=state)
    result = plugin.ensure_indexed(tmp_path)
    assert result.ok is True
    assert result.outcome == OUTCOME_UPDATED
    assert runner.graphify_calls[0][1] == "update"
    assert state.get_last_synced_sha(tmp_path, GRAPHIFY_PLUGIN_NAME) == "newsha"


def test_skip_when_sha_matches_no_subprocess(tmp_path: Path) -> None:
    _mark_indexed(tmp_path)
    state = MemoryPluginSyncStateStore()
    state.set_last_synced_sha(tmp_path, GRAPHIFY_PLUGIN_NAME, "same")
    runner = FakeRunner(head_sha="same")
    bus = EventBus()
    events: list[str] = []
    bus.subscribe(EVENT_PLUGIN_SKIPPED, lambda e: events.append(e.type))
    bus.subscribe(EVENT_PLUGIN_FINISHED, lambda e: events.append(e.type))
    bus.subscribe(EVENT_PLUGIN_STARTED, lambda e: events.append(e.type))
    plugin = _plugin(tmp_path, runner, bus=bus, state=state)
    result = plugin.ensure_indexed(tmp_path)
    assert result.ok is True
    assert result.outcome == OUTCOME_SKIPPED
    assert runner.graphify_calls == []
    assert EVENT_PLUGIN_STARTED not in events
    assert events == [EVENT_PLUGIN_SKIPPED, EVENT_PLUGIN_FINISHED]


def test_failed_exit_and_timeout(tmp_path: Path) -> None:
    fail = _plugin(tmp_path, FakeRunner(returncode=3))
    bad = fail.ensure_indexed(tmp_path)
    assert bad.ok is False
    assert bad.exit_code == 3

    timed = _plugin(tmp_path, FakeRunner(raise_timeout=True))
    out = timed.ensure_indexed(tmp_path)
    assert out.ok is False
    assert "timed out" in (out.error or "")


def test_oserror(tmp_path: Path) -> None:
    plugin = _plugin(tmp_path, FakeRunner(raise_oserror=True))
    result = plugin.ensure_indexed(tmp_path)
    assert result.ok is False
    assert "failed to execute" in (result.error or "")


def test_extract_publishes_started_finished(tmp_path: Path) -> None:
    bus = EventBus()
    seen: list[str] = []
    bus.subscribe(EVENT_PLUGIN_STARTED, lambda e: seen.append(e.type))
    bus.subscribe(EVENT_PLUGIN_FINISHED, lambda e: seen.append(e.type))
    plugin = _plugin(tmp_path, FakeRunner(), bus=bus)
    plugin.ensure_indexed(tmp_path)
    assert seen == [EVENT_PLUGIN_STARTED, EVENT_PLUGIN_FINISHED]


def test_attach_required_raises(tmp_path: Path) -> None:
    mgr = PluginManager()
    with pytest.raises(ToolNotFoundError):
        attach_graphify_plugin(
            mgr,
            sync_state=MemoryPluginSyncStateStore(),
            binary_override=tmp_path / "missing",
            required=True,
        )


def test_manager_routing(tmp_path: Path) -> None:
    runner = FakeRunner()
    host = _plugin(tmp_path, runner)
    mgr = PluginManager()
    mgr.register(
        PluginInfo(name=GRAPHIFY_PLUGIN_NAME, command=("graphify",), enabled=True)
    )
    mgr.set_host(GRAPHIFY_PLUGIN_NAME, host)
    out = mgr.invoke(GRAPHIFY_PLUGIN_NAME, "sync_repo", {"path": str(tmp_path)})
    assert out["ok"] is True
    assert out["outcome"] == OUTCOME_EXTRACTED


def test_missing_directory(tmp_path: Path) -> None:
    plugin = _plugin(tmp_path, FakeRunner())
    result = plugin.ensure_indexed(tmp_path / "missing")
    assert result.ok is False
    assert "not a directory" in (result.error or "")


def test_invoke_health_extract_update_and_errors(tmp_path: Path) -> None:
    runner = FakeRunner()
    plugin = _plugin(tmp_path, runner)
    info = PluginInfo(name=GRAPHIFY_PLUGIN_NAME, command=("graphify",), enabled=True)
    health = plugin.invoke(info, "health", {})
    assert health["ok"] is True

    with pytest.raises(ValueError, match="cannot handle"):
        plugin.invoke(
            PluginInfo(name="other", command=("x",), enabled=True),
            "sync_repo",
            {},
        )
    bad = plugin.invoke(info, "sync_repo", {})
    assert bad["ok"] is False

    extract = plugin.invoke(info, "extract_repo", {"path": str(tmp_path)})
    assert extract["ok"] is True
    assert runner.graphify_calls[-1][1] == "extract"

    update = plugin.invoke(info, "update_repo", {"path": str(tmp_path)})
    assert update["ok"] is True
    assert runner.graphify_calls[-1][1] == "update"

    unsupported = plugin.invoke(info, "explode", {"path": str(tmp_path)})
    assert unsupported["ok"] is False
    err = unsupported["error"]
    assert isinstance(err, str) and "unsupported" in err


def test_success_without_git_head_does_not_record(tmp_path: Path) -> None:
    state = MemoryPluginSyncStateStore()
    plugin = _plugin(tmp_path, FakeRunner(git_returncode=1, head_sha=None), state=state)
    result = plugin.ensure_indexed(tmp_path)
    assert result.ok is True
    assert result.detail.get("recorded_sha") is None
    assert state.get_last_synced_sha(tmp_path, GRAPHIFY_PLUGIN_NAME) is None


def test_git_oserror_and_attach_optional(tmp_path: Path) -> None:
    _mark_indexed(tmp_path)
    state = MemoryPluginSyncStateStore()
    state.set_last_synced_sha(tmp_path, GRAPHIFY_PLUGIN_NAME, "x")
    plugin = _plugin(tmp_path, FakeRunner(git_oserror=True), state=state)
    # cannot resolve HEAD → do not skip; attempt update
    result = plugin.ensure_indexed(tmp_path)
    assert result.outcome == OUTCOME_UPDATED

    mgr = PluginManager()
    assert (
        attach_graphify_plugin(
            mgr,
            sync_state=MemoryPluginSyncStateStore(),
            binary_override=tmp_path / "missing",
            required=False,
        )
        is None
    )


def test_create_with_runner(tmp_path: Path) -> None:
    binary = tmp_path / "graphify"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    binary.chmod(0o755)
    runner = FakeRunner()
    plugin = GraphifyPlugin.create(
        binary_override=binary,
        runner=runner,
        sync_state=MemoryPluginSyncStateStore(),
        git_binary=tmp_path / "git",
    )
    plugin.ensure_indexed(tmp_path)
    assert runner.graphify_calls
