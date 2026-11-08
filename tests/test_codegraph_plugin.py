# SPDX-License-Identifier: Apache-2.0
"""Unit tests for the CodeGraph plugin (subprocess mocked)."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from workgraph.events import EventBus
from workgraph.plugins import PluginInfo, PluginManager
from workgraph.plugins.codegraph import (
    CODEGRAPH_INDEX_DIR,
    CODEGRAPH_PLUGIN_NAME,
    INDEX_BROKEN,
    INDEX_MISSING,
    INDEX_OK,
    REBUILD_COOLDOWN_SECONDS,
    CodeGraphPlugin,
    attach_codegraph_plugin,
    index_state,
)
from workgraph.plugins.resolve import ToolNotFoundError, resolve_tool_binary
from workgraph.plugins.result import EVENT_PLUGIN_FINISHED, EVENT_PLUGIN_STARTED


class FakeRunner:
    """Records argv and returns a canned CompletedProcess."""

    def __init__(
        self,
        *,
        returncode: int = 0,
        stdout: str = "ok",
        stderr: str = "",
        raise_timeout: bool = False,
    ) -> None:
        self.calls: list[list[str]] = []
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self.raise_timeout = raise_timeout

    def run(
        self,
        argv: Sequence[str],
        *,
        timeout: float,
        cwd: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del cwd
        self.calls.append(list(argv))
        if self.raise_timeout:
            raise subprocess.TimeoutExpired(cmd=list(argv), timeout=timeout)
        return subprocess.CompletedProcess(
            args=list(argv),
            returncode=self.returncode,
            stdout=self.stdout,
            stderr=self.stderr,
        )


def _plugin(
    tmp_path: Path,
    runner: FakeRunner,
    *,
    bus: EventBus | None = None,
    timeout: float = 30.0,
) -> CodeGraphPlugin:
    binary = tmp_path / "fake-codegraph"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    binary.chmod(0o755)
    return CodeGraphPlugin(
        binary=binary, timeout_seconds=timeout, bus=bus, runner=runner
    )


def test_has_index_detects_marker(tmp_path: Path) -> None:
    assert CodeGraphPlugin.has_index(tmp_path) is False
    (tmp_path / CODEGRAPH_INDEX_DIR).mkdir()
    assert CodeGraphPlugin.has_index(tmp_path) is True


def test_ensure_indexed_calls_init_when_missing(tmp_path: Path) -> None:
    runner = FakeRunner()
    plugin = _plugin(tmp_path, runner)
    result = plugin.ensure_indexed(tmp_path)
    assert result.ok is True
    assert result.operation == "init_repo"
    assert runner.calls[0][1:] == ["init", str(tmp_path.resolve())]


def _usable_index(repo: Path) -> None:
    (repo / CODEGRAPH_INDEX_DIR).mkdir()
    (repo / CODEGRAPH_INDEX_DIR / "codegraph.db").write_bytes(b"")


def test_ensure_indexed_calls_sync_when_present(tmp_path: Path) -> None:
    _usable_index(tmp_path)
    runner = FakeRunner()
    plugin = _plugin(tmp_path, runner)
    result = plugin.ensure_indexed(tmp_path)
    assert result.ok is True
    assert result.operation == "sync_repo"
    assert runner.calls[0][1:] == ["sync", str(tmp_path.resolve())]


def test_index_state(tmp_path: Path) -> None:
    assert index_state(tmp_path) == INDEX_MISSING
    (tmp_path / CODEGRAPH_INDEX_DIR).mkdir()
    (tmp_path / CODEGRAPH_INDEX_DIR / "daemon.log").write_text("")
    assert index_state(tmp_path) == INDEX_BROKEN
    (tmp_path / CODEGRAPH_INDEX_DIR / "renamed-by-future-codegraph.db").write_bytes(b"")
    assert index_state(tmp_path) == INDEX_OK


def test_index_folder_without_database_is_reinitialised_not_synced(
    tmp_path: Path,
) -> None:
    """A `.codegraph/` without a database makes CodeGraph fall back to a
    parent project: `sync` would sync (and time out on) the whole workspace."""
    (tmp_path / CODEGRAPH_INDEX_DIR).mkdir()
    (tmp_path / CODEGRAPH_INDEX_DIR / ".gitignore").write_text("*\n")
    runner = FakeRunner()
    result = _plugin(tmp_path, runner).ensure_indexed(tmp_path)
    assert [c[1:] for c in runner.calls] == [["init", str(tmp_path.resolve())]]
    assert result.ok is True
    assert result.operation == "init_repo"
    assert result.detail["repair"] == "index_without_database"


class ScriptedRunner(FakeRunner):
    """Returns a different (returncode, stderr) per call, in order."""

    def __init__(self, script: list[tuple[int, str]]) -> None:
        super().__init__()
        self.script = list(script)

    def run(
        self,
        argv: Sequence[str],
        *,
        timeout: float,
        cwd: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del timeout, cwd
        self.calls.append(list(argv))
        code, err = self.script.pop(0)
        return subprocess.CompletedProcess(list(argv), code, "", err)


_SCHEMA_ERROR = "✗ Failed to sync: no such table: unresolved_refs\n"


def test_corrupt_index_sync_error_triggers_one_full_rebuild(tmp_path: Path) -> None:
    _usable_index(tmp_path)
    runner = ScriptedRunner([(1, _SCHEMA_ERROR), (0, "")])
    result = _plugin(tmp_path, runner).ensure_indexed(tmp_path)
    repo = str(tmp_path.resolve())
    assert [c[1:] for c in runner.calls] == [["sync", repo], ["index", "-q", repo]]
    assert result.ok is True
    assert result.operation == "rebuild_repo"
    assert result.detail["repair"] == "rebuild_after_corrupt_index"
    assert "unresolved_refs" in result.detail["sync_error"]


def test_failed_rebuild_waits_out_cooldown_then_retries(tmp_path: Path) -> None:
    _usable_index(tmp_path)
    now = [1000.0]
    runner = ScriptedRunner(
        [
            (1, _SCHEMA_ERROR),  # sync
            (1, "boom"),  # rebuild fails
            (1, _SCHEMA_ERROR),  # sync inside cooldown
            (1, _SCHEMA_ERROR),  # sync after cooldown
            (0, ""),  # rebuild succeeds
        ]
    )
    plugin = _plugin(tmp_path, runner)
    plugin.clock = lambda: now[0]

    first = plugin.ensure_indexed(tmp_path)  # sync fails, rebuild fails
    assert first.ok is False
    assert first.operation == "rebuild_repo"

    now[0] += 60.0  # inside the cooldown: sync only, no rebuild
    second = plugin.ensure_indexed(tmp_path)
    assert second.operation == "sync_repo"
    assert second.detail["repair"] == "rebuild_skipped_cooldown"

    now[0] += REBUILD_COOLDOWN_SECONDS  # after it: rebuild again, succeeds
    third = plugin.ensure_indexed(tmp_path)
    assert third.ok is True
    assert third.operation == "rebuild_repo"
    ops = [c[1] for c in runner.calls]
    assert ops == ["sync", "index", "sync", "sync", "index"]


def test_ordinary_sync_failure_is_not_rebuilt(tmp_path: Path) -> None:
    _usable_index(tmp_path)
    runner = ScriptedRunner([(1, "✗ Failed to sync: index is locked by pid 42")])
    result = _plugin(tmp_path, runner).ensure_indexed(tmp_path)
    assert [c[1] for c in runner.calls] == ["sync"]
    assert result.ok is False
    assert "repair" not in result.detail


def test_failed_exit_code(tmp_path: Path) -> None:
    bus = EventBus()
    finished: list[object] = []
    bus.subscribe(EVENT_PLUGIN_FINISHED, lambda e: finished.append(e.payload))
    runner = FakeRunner(returncode=2, stderr="boom")
    plugin = _plugin(tmp_path, runner, bus=bus)
    result = plugin.ensure_indexed(tmp_path)
    assert result.ok is False
    assert result.exit_code == 2
    assert result.stderr == "boom"
    assert result.error is not None
    assert finished and finished[0]["ok"] is False  # type: ignore[index]


def test_timeout(tmp_path: Path) -> None:
    runner = FakeRunner(raise_timeout=True)
    plugin = _plugin(tmp_path, runner, timeout=1.5)
    result = plugin.ensure_indexed(tmp_path)
    assert result.ok is False
    assert result.exit_code is None
    assert "timed out" in (result.error or "")


def test_missing_directory(tmp_path: Path) -> None:
    plugin = _plugin(tmp_path, FakeRunner())
    result = plugin.ensure_indexed(tmp_path / "nope")
    assert result.ok is False
    assert "not a directory" in (result.error or "")


def test_publishes_events(tmp_path: Path) -> None:
    bus = EventBus()
    seen: list[str] = []
    bus.subscribe(EVENT_PLUGIN_STARTED, lambda e: seen.append(e.type))
    bus.subscribe(EVENT_PLUGIN_FINISHED, lambda e: seen.append(e.type))
    plugin = _plugin(tmp_path, FakeRunner(), bus=bus)
    plugin.ensure_indexed(tmp_path)
    assert seen == [EVENT_PLUGIN_STARTED, EVENT_PLUGIN_FINISHED]


def test_manager_set_host_routing(tmp_path: Path) -> None:
    runner = FakeRunner()
    host = _plugin(tmp_path, runner)
    mgr = PluginManager()
    mgr.register(
        PluginInfo(name=CODEGRAPH_PLUGIN_NAME, command=("codegraph",), enabled=True)
    )
    mgr.set_host(CODEGRAPH_PLUGIN_NAME, host)
    out = mgr.invoke(CODEGRAPH_PLUGIN_NAME, "sync_repo", {"path": str(tmp_path)})
    assert out["ok"] is True
    assert runner.calls


def test_resolve_tool_binary_missing() -> None:
    with pytest.raises(ToolNotFoundError, match="not found on PATH"):
        resolve_tool_binary("definitely-not-a-real-workgraph-tool-xyz")


def test_resolve_tool_binary_bad_override(tmp_path: Path) -> None:
    missing = tmp_path / "missing-bin"
    with pytest.raises(ToolNotFoundError, match="configured path"):
        resolve_tool_binary("codegraph", missing)


def test_attach_required_raises(tmp_path: Path) -> None:
    mgr = PluginManager()
    with pytest.raises(ToolNotFoundError):
        attach_codegraph_plugin(
            mgr,
            binary_override=tmp_path / "no-such-binary",
            required=True,
        )


def test_attach_optional_skips(tmp_path: Path) -> None:
    mgr = PluginManager()
    assert (
        attach_codegraph_plugin(
            mgr,
            binary_override=tmp_path / "no-such-binary",
            required=False,
        )
        is None
    )


def test_attach_registers_host(tmp_path: Path) -> None:
    binary = tmp_path / "codegraph"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    binary.chmod(0o755)
    mgr = PluginManager()
    bus = EventBus()
    plugin = attach_codegraph_plugin(
        mgr, binary_override=binary, bus=bus, required=True
    )
    assert plugin is not None
    assert mgr.get(CODEGRAPH_PLUGIN_NAME).enabled is True
    # Force init path via invoke without real CLI: swap runner
    fake = FakeRunner()
    plugin.runner = fake
    result = mgr.invoke(CODEGRAPH_PLUGIN_NAME, "sync_repo", {"path": str(tmp_path)})
    assert result["ok"] is True
    assert fake.calls[0][1] == "init"


def test_invoke_health_and_init_repo(tmp_path: Path) -> None:
    runner = FakeRunner()
    plugin = _plugin(tmp_path, runner)
    info = PluginInfo(name=CODEGRAPH_PLUGIN_NAME, command=("codegraph",), enabled=True)
    health = plugin.invoke(info, "health", {})
    assert health["ok"] is True
    detail = health["detail"]
    assert isinstance(detail, dict)
    assert "binary" in detail

    init = plugin.invoke(info, "init_repo", {"path": str(tmp_path)})
    assert init["ok"] is True
    assert runner.calls[-1][1] == "init"


def test_invoke_rejects_wrong_plugin_and_bad_payload(tmp_path: Path) -> None:
    plugin = _plugin(tmp_path, FakeRunner())
    with pytest.raises(ValueError, match="cannot handle"):
        plugin.invoke(
            PluginInfo(name="other", command=("x",), enabled=True),
            "sync_repo",
            {},
        )
    bad = plugin.invoke(
        PluginInfo(name=CODEGRAPH_PLUGIN_NAME, command=("x",), enabled=True),
        "sync_repo",
        {},
    )
    assert bad["ok"] is False
    unsupported = plugin.invoke(
        PluginInfo(name=CODEGRAPH_PLUGIN_NAME, command=("x",), enabled=True),
        "explode",
        {"path": str(tmp_path)},
    )
    assert unsupported["ok"] is False
    err = unsupported["error"]
    assert isinstance(err, str) and "unsupported" in err


def test_oserror_from_runner(tmp_path: Path) -> None:
    class BoomRunner:
        def run(
            self,
            argv: Sequence[str],
            *,
            timeout: float,
            cwd: Path | None = None,
        ) -> subprocess.CompletedProcess[str]:
            raise OSError("exec format error")

    plugin = CodeGraphPlugin(
        binary=tmp_path / "x",
        runner=BoomRunner(),
    )
    (tmp_path / "x").write_text("", encoding="utf-8")
    result = plugin.ensure_indexed(tmp_path)
    assert result.ok is False
    assert "failed to execute" in (result.error or "")


def test_create_with_override_and_runner(tmp_path: Path) -> None:
    binary = tmp_path / "codegraph"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    binary.chmod(0o755)
    runner = FakeRunner()
    plugin = CodeGraphPlugin.create(binary_override=binary, runner=runner)
    plugin.ensure_indexed(tmp_path)
    assert runner.calls


def test_subprocess_runner_executes(tmp_path: Path) -> None:
    script = tmp_path / "echo-ok"
    script.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
    script.chmod(0o755)
    from workgraph.plugins.process import SubprocessRunner

    completed = SubprocessRunner().run([str(script)], timeout=5.0)
    assert completed.returncode == 0
    assert "hi" in completed.stdout


def test_resolve_override_ok(tmp_path: Path) -> None:
    binary = tmp_path / "codegraph"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    binary.chmod(0o755)
    assert resolve_tool_binary("codegraph", binary) == binary.resolve()
