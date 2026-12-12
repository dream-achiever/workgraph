# SPDX-License-Identifier: Apache-2.0
"""Hooks listed under ``remove`` / ``disable_plugins`` in ~/.agents/hooks.json
are taken out of every managed client on sync, and stay out (hook_prune)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths, run_sync

CM = "node /x/context-mode/hook.mjs --agent claude-code"
GUARD = "/opt/bin/workgraph-notify -m done"  # any workgraph hook


def _ok(argv: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
    """Stands in for the claude CLI: every call succeeds, nothing runs."""
    return subprocess.CompletedProcess(argv, 0, "", "")


@pytest.fixture(autouse=True)
def _no_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("workgraph.agents.sync.shutil.which", lambda _n: None)


def _w(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def _r(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def hub(tmp_path: Path) -> HubPaths:
    paths = HubPaths(tmp_path / "home")
    _w(paths.registry, {"servers": {}})
    _w(paths.projects_config, {"roots": []})
    return paths


def _sync(paths: HubPaths) -> Any:
    return run_sync(paths, run=_ok, claude_bin="claude", projects=False)


def _claude() -> dict[str, Any]:
    return {
        "enabledPlugins": {"context-mode@context-mode": True, "other@x": True},
        "hooks": {
            "PostToolUse": [
                {"matcher": "*", "hooks": [{"type": "command", "command": "git-ai"}]},
                {"matcher": "Bash", "hooks": [{"type": "command", "command": CM}]},
            ],
            "PreToolUse": [
                {"hooks": [{"type": "command", "command": CM}, {"command": "mine"}]}
            ],
        },
    }


def test_listed_hooks_and_plugins_are_removed_others_kept(hub: HubPaths) -> None:
    _w(hub.home / ".claude/settings.json", _claude())
    _w(
        hub.agents_dir / "hooks.json",
        {
            "remove": ["context-mode/hook.mjs"],
            "disable_plugins": ["context-mode@context-mode"],
        },
    )
    report = _sync(hub)
    data = _r(hub.home / ".claude/settings.json")
    post = data["hooks"]["PostToolUse"]
    assert [g["hooks"][0]["command"] for g in post] == ["git-ai"]  # empty group gone
    pre = [h["command"] for g in data["hooks"]["PreToolUse"] for h in g["hooks"]]
    assert CM not in pre and "mine" in pre  # the rest of a group stays, in order
    assert data["enabledPlugins"] == {
        "context-mode@context-mode": False,
        "other@x": True,
    }
    assert any("plugin context-mode@context-mode off" in c for c in report.changes)
    # a context-mode upgrade puts its hook back: the next sync removes it again
    data["hooks"]["PostToolUse"].append({"hooks": [{"command": CM}]})
    _w(hub.home / ".claude/settings.json", data)
    _sync(hub)
    again = _r(hub.home / ".claude/settings.json")["hooks"]["PostToolUse"]
    assert [h["command"] for g in again for h in g["hooks"]] == ["git-ai"]


def test_no_removal_list_leaves_every_hook_alone(hub: HubPaths) -> None:
    before = _claude()
    _w(hub.home / ".claude/settings.json", before)
    _sync(hub)
    data = _r(hub.home / ".claude/settings.json")
    assert data["enabledPlugins"] == before["enabledPlugins"]
    cmds = [h["command"] for g in data["hooks"]["PostToolUse"] for h in g["hooks"]]
    assert CM in cmds and "git-ai" in cmds


def test_a_pattern_never_removes_workgraphs_own_hooks(hub: HubPaths) -> None:
    _w(
        hub.home / ".claude/settings.json",
        {"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": GUARD}]}]}},
    )
    _w(hub.agents_dir / "hooks.json", {"remove": ["workgraph", "-m "]})
    _sync(hub)
    pre = _r(hub.home / ".claude/settings.json")["hooks"]["PreToolUse"]
    assert any(h["command"] == GUARD for g in pre for h in g["hooks"])


def test_other_files_in_a_hooks_folder_are_pruned_too(hub: HubPaths) -> None:
    other = hub.home / ".copilot/hooks/context-mode-vscode.json"
    _w(
        other,
        {"hooks": {"PostToolUse": [{"command": CM}], "Stop": [{"command": "keep"}]}},
    )
    _w(hub.agents_dir / "hooks.json", {"remove": ["context-mode/hook.mjs"]})
    _sync(hub)
    data = _r(other)["hooks"]
    assert data["PostToolUse"] == [] and data["Stop"] == [{"command": "keep"}]


def test_flat_cursor_layout_is_pruned(hub: HubPaths) -> None:
    path = hub.home / ".cursor/hooks.json"
    _w(path, {"version": 1, "postToolUse": [{"command": CM}, {"command": "git-ai"}]})
    _w(hub.agents_dir / "hooks.json", {"remove": ["context-mode/hook.mjs"]})
    _sync(hub)
    data = _r(path)
    assert data["postToolUse"] == [{"command": "git-ai"}] and data["version"] == 1
