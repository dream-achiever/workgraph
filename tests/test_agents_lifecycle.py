# SPDX-License-Identifier: Apache-2.0
"""Agent hub consent and undo: hub.json, init, uninstall, restore (plan E7)."""

from __future__ import annotations

import json
import subprocess
import tomllib
from pathlib import Path
from typing import Any

import pytest

from workgraph.__main__ import build_parser
from workgraph.agents import HubPaths, guard, run_sync
from workgraph.agents.cli import cmd_agents
from workgraph.agents.clientset import hub_config_path, load_enabled
from workgraph.agents.context import SyncContext
from workgraph.agents.lifecycle import list_backups, restore_backup, uninstall_hub
from workgraph.agents.mcp_clients import CLIENTS_BY_NAME, read_client


class FakeRunner:
    """Records claude CLI calls and applies add/remove to ~/.claude.json."""

    def __init__(self, home: Path) -> None:
        self.home = home
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        argv = list(argv)
        self.calls.append(argv)
        path = self.home / ".claude.json"
        data = json.loads(path.read_text()) if path.is_file() else {}
        servers = data.setdefault("mcpServers", {})
        if argv[1:3] == ["mcp", "add-json"]:
            servers[argv[5]] = json.loads(argv[6])
        elif argv[1:3] == ["mcp", "remove"]:
            servers.pop(argv[-1], None)
        path.write_text(json.dumps(data))
        return subprocess.CompletedProcess(argv, 0, "", "")


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n")


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text())


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "workgraph.agents.mcp_clients.SYSTEM_APPLICATIONS", tmp_path / "no-apps"
    )
    monkeypatch.setattr("workgraph.agents.sync.shutil.which", lambda _n: None)


@pytest.fixture
def hub(tmp_path: Path) -> HubPaths:
    paths = HubPaths(tmp_path / "home")
    _write_json(
        paths.registry,
        {
            "servers": {
                "fs": {"command": "~/bin/fs", "args": ["~/Desktop"]},
                "docs": {"url": "https://docs.example/mcp"},
            }
        },
    )
    _write_json(paths.projects_config, {"roots": []})
    paths.instructions.parent.mkdir(parents=True, exist_ok=True)
    paths.instructions.write_text("# Rules\n\nBe careful.\n")
    for rel in (".claude", ".cursor", ".gemini", ".codex", ".copilot"):
        (paths.home / rel).mkdir(parents=True, exist_ok=True)
    # The developer's own content, which must survive an uninstall.
    (paths.home / ".claude/CLAUDE.md").write_text("# Mine\n\nKeep me.\n")
    _write_json(paths.home / ".cursor/mcp.json", {"mcpServers": {"own": {"url": "x"}}})
    return paths


def _sync(paths: HubPaths, runner: FakeRunner, **kw: Any) -> Any:
    kw.setdefault("projects", False)
    return run_sync(paths, run=runner, claude_bin="claude", **kw)


def test_no_hub_json_keeps_managing_every_installed_client(hub: HubPaths) -> None:
    assert load_enabled(hub) is None
    _sync(hub, FakeRunner(hub.home))
    assert "fs" in _read_json(hub.home / ".cursor/mcp.json")["mcpServers"]
    assert "fs" in _read_json(hub.home / ".gemini/settings.json")["mcpServers"]


def test_hub_json_limits_every_kind_of_write(hub: HubPaths) -> None:
    _write_json(hub_config_path(hub), {"clients": ["cursor"]})
    _sync(hub, FakeRunner(hub.home))
    assert "fs" in _read_json(hub.home / ".cursor/mcp.json")["mcpServers"]
    assert (hub.home / ".cursor/skills").is_symlink()
    assert (hub.home / ".cursor/rules/central-agents.mdc").is_file()
    # Not managed: no MCP, hooks, skills or instructions written.
    assert not (hub.home / ".gemini/settings.json").exists()
    assert not (hub.home / ".gemini/skills").exists()
    assert not (hub.home / ".codex/config.toml").exists()
    assert "CENTRAL-AGENTS" not in (hub.home / ".claude/CLAUDE.md").read_text()
    assert not (hub.home / ".claude.json").exists()


def test_bad_hub_json_is_an_error(hub: HubPaths) -> None:
    _write_json(hub_config_path(hub), {"clients": ["claude", "notepad"]})
    with pytest.raises(ValueError, match="notepad"):
        load_enabled(hub)


def test_uninstall_removes_only_what_the_hub_wrote(hub: HubPaths) -> None:
    runner = FakeRunner(hub.home)
    _sync(hub, runner)
    cursor = hub.home / ".cursor/mcp.json"
    data = _read_json(cursor)
    data["mcpServers"]["docs"]["url"] = "https://edited.example/mcp"  # user edit
    _write_json(cursor, data)
    gemini = hub.home / ".gemini/settings.json"
    assert "BeforeTool" in _read_json(gemini)["hooks"]

    dry = uninstall_hub(SyncContext(hub, dry_run=True, run=runner, claude_bin="claude"))
    assert any("cursor: remove MCP fs" in a for a in dry.actions)
    assert "fs" in _read_json(cursor)["mcpServers"]  # dry run changed nothing

    ctx = SyncContext(hub, run=runner, claude_bin="claude")
    uninstall_hub(ctx)

    servers = _read_json(cursor)["mcpServers"]
    assert set(servers) == {"own", "docs"}  # user's own + hand-edited kept
    assert "fs" not in _read_json(gemini)["mcpServers"]
    assert "BeforeTool" not in _read_json(gemini).get("hooks", {})
    assert "fs" not in tomllib.loads((hub.home / ".codex/config.toml").read_text()).get(
        "mcp_servers", {}
    )
    assert not _read_json(hub.home / ".claude.json")["mcpServers"]
    assert (hub.home / ".claude/CLAUDE.md").read_text() == "# Mine\n\nKeep me.\n"
    assert not (hub.home / ".claude/skills").exists()
    assert not (hub.home / ".copilot/copilot-instructions.md").exists()
    assert not (hub.home / ".cursor/rules/central-agents.mdc").exists()
    assert hub.skills_dir.is_dir() and hub.instructions.is_file()  # never deleted
    assert load_enabled(hub) == frozenset()

    # A later sync (autosync, `workgraph update`) must not put it back.
    _sync(hub, runner)
    assert "fs" not in _read_json(cursor)["mcpServers"]
    assert not (hub.home / ".claude/skills").exists()

    # And the whole uninstall can be undone from its backup.
    pairs = restore_backup(hub, ctx.stamp, apply=True)
    assert any(original == cursor for _b, original in pairs)
    assert "fs" in _read_json(cursor)["mcpServers"]


def test_uninstall_one_client_keeps_the_others(hub: HubPaths) -> None:
    runner = FakeRunner(hub.home)
    _sync(hub, runner)
    uninstall_hub(SyncContext(hub, run=runner, claude_bin="claude"), ["gemini"])
    assert "fs" not in _read_json(hub.home / ".gemini/settings.json")["mcpServers"]
    assert "fs" in _read_json(hub.home / ".cursor/mcp.json")["mcpServers"]
    enabled = load_enabled(hub)
    assert enabled is not None and "gemini" not in enabled and "cursor" in enabled


def test_restore_refuses_paths_outside_home(hub: HubPaths, tmp_path: Path) -> None:
    outside = tmp_path / "elsewhere.txt"
    folder = hub.backups_dir / "20260101-000000"
    stolen = folder / str(outside.resolve()).lstrip("/")
    stolen.parent.mkdir(parents=True)
    stolen.write_text("x")
    assert restore_backup(hub, "20260101-000000", apply=True) == []
    assert not outside.exists()
    assert [p.name for p in list_backups(hub)] == ["20260101-000000"]
    with pytest.raises(ValueError):
        restore_backup(hub, "missing")


def _cli(hub: HubPaths, *argv: str) -> int:
    args = build_parser().parse_args(["agents", "--home", str(hub.home), *argv])
    return cmd_agents(args)


def test_cli_init_previews_then_writes_only_chosen_clients(
    hub: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _cli(hub, "init", "--clients", "cursor") == 0  # no tty, no --yes
    out = capsys.readouterr().out
    assert "preview for: cursor" in out and "re-run with --yes" in out
    assert load_enabled(hub) is None
    assert "fs" not in read_client(SyncContext(hub), CLIENTS_BY_NAME["cursor"])

    assert _cli(hub, "init", "--clients", "cursor", "--yes") == 0
    assert load_enabled(hub) == frozenset({"cursor"})
    assert "fs" in _read_json(hub.home / ".cursor/mcp.json")["mcpServers"]
    assert not (hub.home / ".gemini/settings.json").exists()

    assert _cli(hub, "init", "--clients", "notepad", "--yes") == 2


def test_cli_uninstall_dry_run_then_apply(
    hub: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _cli(hub, "init", "--clients", "cursor", "--yes") == 0
    capsys.readouterr()
    assert _cli(hub, "uninstall") == 0
    assert "would remove" in capsys.readouterr().out
    assert "fs" in _read_json(hub.home / ".cursor/mcp.json")["mcpServers"]
    assert _cli(hub, "uninstall", "--yes") == 0
    assert "agents restore" in capsys.readouterr().out
    assert "fs" not in _read_json(hub.home / ".cursor/mcp.json")["mcpServers"]


@pytest.mark.parametrize(
    "command",
    ["workgraph agents uninstall --yes", "workgraph agents restore 2026 --yes"],
)
def test_guard_treats_uninstall_and_restore_as_human_only(command: str) -> None:
    decision = guard.classify(
        {"tool_name": "Bash", "tool_input": {"command": command}, "session_id": "s"},
        {},
    )[0]
    assert decision.severity == "ask"
    assert decision.rule == "hub-human-only"


def test_two_runs_in_the_same_second_get_separate_backup_folders(
    hub: HubPaths,
) -> None:
    """Regression: a shared per-second folder made the second run skip its
    backups ("once per run"), so a restore brought back stale content."""
    first, second = SyncContext(hub), SyncContext(hub)
    assert first.stamp != second.stamp
