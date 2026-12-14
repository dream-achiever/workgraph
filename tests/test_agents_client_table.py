# SPDX-License-Identifier: Apache-2.0
"""Clients, quirks and doctor rules as data (ADR-0048)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths, run_sync
from workgraph.agents import doctor as hub_doctor
from workgraph.agents.client_table import (
    builtin_clients,
    load_clients,
    user_table_path,
)
from workgraph.agents.clientset import hub_config_path
from workgraph.agents.context import SyncContext
from workgraph.agents.hooks import HOOK_CLIENTS
from workgraph.agents.lifecycle import uninstall_hub
from workgraph.agents.mcp_clients import CLIENTS

WINDSURF = """
[clients.windsurf]
installed = ".codeium/windsurf"
mcp = { path = ".codeium/windsurf/mcp_config.json", key = "mcpServers", \
template = "cursor-like" }
skills = ".codeium/windsurf/skills"
instructions = { kind = "link", path = ".codeium/windsurf/memories/global_rules.md" }
quirks = ["Reads global rules from one file only."]
"""


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n")


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "workgraph.agents.mcp_clients.SYSTEM_APPLICATIONS", tmp_path / "no-apps"
    )
    monkeypatch.setattr("workgraph.agents.sync.shutil.which", lambda _n: None)


@pytest.fixture
def hub(tmp_path: Path) -> HubPaths:
    paths = HubPaths(tmp_path / "home")
    _write_json(paths.registry, {"servers": {"docs": {"url": "https://d.example/mcp"}}})
    _write_json(paths.projects_config, {"roots": []})
    paths.instructions.parent.mkdir(parents=True, exist_ok=True)
    paths.instructions.write_text("# Rules\n")
    return paths


def _runner(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(list(argv), 0, "", "")


def test_builtin_table_matches_the_clients_workgraph_always_supported() -> None:
    assert [c.name for c in CLIENTS] == [
        "claude",
        "cursor",
        "vscode",
        "junie",
        "kiro",
        "copilot",
        "gemini",
        "codex",
    ]
    # VS Code and Junie hook formats verified in ADR-0068; Codex prompt hook only.
    assert {c.name for c in HOOK_CLIENTS} == {
        "claude",
        "cursor",
        "gemini",
        "vscode",
        "junie",
        "codex",
    }
    codex = builtin_clients()["codex"]
    assert codex.mcp is not None and codex.mcp.format == "toml"
    assert builtin_clients()["claude"].mcp.writer == "claude-cli"  # type: ignore[union-attr]


def test_a_new_client_is_one_table_entry(hub: HubPaths) -> None:
    user_table_path(hub).write_text(WINDSURF)
    (hub.home / ".codeium/windsurf").mkdir(parents=True)
    run_sync(hub, projects=False, run=_runner, claude_bin="claude")

    config = json.loads((hub.home / ".codeium/windsurf/mcp_config.json").read_text())
    assert config["mcpServers"]["docs"] == {"url": "https://d.example/mcp"}
    skills = hub.home / ".codeium/windsurf/skills"
    assert skills.is_symlink() and skills.resolve() == hub.skills_dir.resolve()
    rules = hub.home / ".codeium/windsurf/memories/global_rules.md"
    assert rules.is_symlink() and rules.resolve() == hub.instructions.resolve()

    # It can be chosen in hub.json and uninstalled like a built-in one.
    _write_json(hub_config_path(hub), {"clients": ["windsurf"]})
    uninstall_hub(SyncContext(hub, run=_runner, claude_bin="claude"))
    config = json.loads((hub.home / ".codeium/windsurf/mcp_config.json").read_text())
    assert "docs" not in config["mcpServers"]
    assert not skills.exists() and not rules.exists()


def test_continue_and_windsurf_get_the_global_rules(hub: HubPaths) -> None:
    (hub.home / ".continue").mkdir(parents=True)
    (hub.home / ".codeium/windsurf").mkdir(parents=True)
    own = hub.home / ".devin/global_rules.md"  # never replace a developer's own file
    run_sync(hub, projects=False, run=_runner, claude_bin="claude")

    for rel in (".continue/rules/central-agents.md", ".devin/global_rules.md"):
        rules = hub.home / rel
        assert rules.is_symlink() and rules.resolve() == hub.instructions.resolve()

    own.unlink()
    own.write_text("mine\n")
    run_sync(hub, projects=False, run=_runner, claude_bin="claude")
    assert own.read_text() == "mine\n"


def test_user_entry_overrides_one_key_of_a_builtin(hub: HubPaths) -> None:
    user_table_path(hub).parent.mkdir(parents=True, exist_ok=True)
    user_table_path(hub).write_text(
        '[clients.cursor]\nmcp = { path = ".cursor/alt.json" }\n'
    )
    cursor = load_clients(hub)["cursor"]
    assert cursor.mcp is not None
    assert cursor.mcp.path == ".cursor/alt.json"
    assert cursor.mcp.template == "cursor-like"  # kept from the built-in
    assert cursor.hooks is not None  # untouched keys stay


@pytest.mark.parametrize(
    ("table", "message"),
    [
        (
            '[clients.x]\nmcp = { path = "a", key = "k", template = "nope" }\n',
            "installed",
        ),
        (
            '[clients.x]\ninstalled = ".x"\nmcp = { path = "a", key = "k", '
            'template = "nope" }\n',
            "template",
        ),
        (
            '[clients.x]\ninstalled = ".x"\nhooks = { path = "h", style = "nested", '
            'events = { before = "B" } }\n',
            "before",
        ),
        ("[clients.x\n", "clients.toml"),
    ],
)
def test_bad_user_table_is_a_named_error(
    hub: HubPaths, table: str, message: str
) -> None:
    user_table_path(hub).write_text(table)
    with pytest.raises(ValueError, match=message):
        load_clients(hub)
    errors = [f for f in hub_doctor.check_clients(hub) if f.level == "error"]
    assert errors and errors[0].area == "clients"


def test_doctor_shows_quirks_of_installed_clients_only(hub: HubPaths) -> None:
    (hub.home / ".junie").mkdir(parents=True)
    messages = [f.message for f in hub_doctor.check_clients(hub)]
    assert any(m.startswith("junie: stdio servers only") for m in messages)
    assert not any(m.startswith("vscode:") for m in messages)  # not installed


def test_capability_map_lists_client_quirks(hub: HubPaths) -> None:
    (hub.home / ".gemini").mkdir(parents=True)
    run_sync(hub, projects=False, run=_runner, claude_bin="claude")
    md = (hub.agents_dir / "CAPABILITIES.md").read_text()
    assert "## Client quirks" in md
    assert "**gemini**: Cannot ask before a tool call" in md


def test_doctor_rules_set_limits_and_silence_with_a_reason(hub: HubPaths) -> None:
    skill = hub.skills_dir / "e2e-thing"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: e2e-thing\ndescription: " + "x" * 320 + "\n---\n"
    )
    assert not [f for f in hub_doctor.check_skills(hub) if "e2e-thing" in f.message]

    _write_json(hub.agents_dir / "doctor.json", {"description_max": {"e2e-*": 300}})
    flagged = [f for f in hub_doctor.check_skills(hub) if "e2e-thing" in f.message]
    assert flagged and "over 300 characters (320)" in flagged[0].message

    (hub.home / ".codex").mkdir(parents=True)
    _write_json(
        hub.agents_dir / "doctor.json",
        {
            "silence": [
                {"area": "guard", "match": "codex"},  # no reason: ignored
                {"area": "guard", "match": "codex", "reason": "no prod access"},
            ]
        },
    )
    findings = hub_doctor.run_doctor(hub)
    assert not any(f.area == "guard" and "codex" in f.message for f in findings)
    assert any("silenced by ~/.agents/doctor.json" in f.message for f in findings)
