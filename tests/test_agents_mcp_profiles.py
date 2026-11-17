# SPDX-License-Identifier: Apache-2.0
"""MCP profiles (plan v3 E5, ADR-0067)."""

from __future__ import annotations

import json
import stat
from argparse import Namespace
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import mcp_profiles as mp
from workgraph.agents.context import HubPaths, SyncContext

SERVERS: dict[str, Any] = {
    "git": {"command": "uvx", "args": ["mcp-server-git"]},
    "files": {"command": "npx", "args": ["fs", "~/code"]},
    "db-qa": {
        "command": "db-mcp",
        "env_from": {"DB_PASSWORD": "keychain:db-qa/reader"},
        "workgraph": {"environments": ["qa"]},
    },
    "db-prod-unguarded": {
        "command": "db-mcp",
        "workgraph": {"environments": ["prod"], "enforced_by": "server-flag"},
    },
    "db-prod-guarded": {
        "command": "db-mcp",
        "workgraph": {
            "environments": ["prod"],
            "access": "read-only",
            "enforced_by": "proxy",
            "gate": True,
        },
    },
    "remote": {"url": "https://mcp.example.test/sse"},
}


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path)
    hub.mcp_dir.mkdir(parents=True)
    hub.agents_dir.mkdir(parents=True)
    hub.registry.write_text(json.dumps({"servers": SERVERS}))
    return hub


def test_add_writes_claude_file_mode_600(paths: HubPaths) -> None:
    mp.add(paths, "code", ["git", "files", "remote"], "code only")
    [(target, changed, skipped)] = mp.write(paths, ["code"])
    assert changed and not skipped
    assert target == mp.out_dir(paths) / "code.claude.json"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    data = json.loads(target.read_text())
    servers = data["mcpServers"]
    assert set(servers) == {"git", "files", "remote"}
    assert servers["git"]["command"] == "uvx"
    assert servers["files"]["args"] == ["fs", str(paths.home / "code")]
    assert servers["remote"]["url"] == "https://mcp.example.test/sse"
    # Unchanged on a second write.
    assert mp.write(paths, ["code"])[0][1] is False


def test_secrets_resolved_at_launch_not_written(paths: HubPaths) -> None:
    mp.add(paths, "data", ["db-qa"])
    text = mp.render(paths, "data")[0]
    entry = json.loads(text)["mcpServers"]["db-qa"]
    assert entry["args"][-4:] == ["agents", "mcp", "run", "db-qa"]
    assert "keychain" not in text and "DB_PASSWORD" not in text


def test_production_needs_proxy_and_gate(paths: HubPaths) -> None:
    with pytest.raises(ValueError, match="read-only proxy and gate"):
        mp.add(paths, "p", ["db-prod-unguarded"])
    mp.add(paths, "p", ["db-prod-guarded"])
    entry = json.loads(mp.render(paths, "p")[0])["mcpServers"]["db-prod-guarded"]
    assert entry["args"][-2:] == ["run", "db-prod-guarded"]


def test_unknown_server_and_bad_name(paths: HubPaths) -> None:
    with pytest.raises(ValueError, match="not in the registry"):
        mp.add(paths, "x", ["nope"])
    with pytest.raises(ValueError, match="profile name"):
        mp.add(paths, "Bad Name", ["git"])
    with pytest.raises(ValueError, match="at least one"):
        mp.add(paths, "x", [])


def test_write_skips_server_that_became_unsafe(paths: HubPaths) -> None:
    mp.add(paths, "p", ["git", "db-prod-guarded"])
    registry = json.loads(paths.registry.read_text())
    registry["servers"]["db-prod-guarded"]["workgraph"]["gate"] = False
    paths.registry.write_text(json.dumps(registry))
    [(target, _, skipped)] = mp.write(paths, ["p"])
    assert skipped and "gate" in skipped[0]
    assert set(json.loads(target.read_text())["mcpServers"]) == {"git"}


def test_remove_deletes_files(paths: HubPaths) -> None:
    mp.add(paths, "code", ["git"])
    mp.write(paths)
    removed = mp.remove(paths, "code")
    assert removed and not removed[0].exists()
    assert mp.load(paths) == {}
    with pytest.raises(ValueError):
        mp.remove(paths, "code")


def test_sync_step_rewrites_and_fixes_mode(paths: HubPaths) -> None:
    mp.add(paths, "code", ["git"])
    [(target, _, _)] = mp.write(paths)
    target.chmod(0o644)
    ctx = SyncContext(paths)
    mp.sync_profiles(ctx)
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    target.write_text("{}")
    mp.sync_profiles(ctx)
    assert "git" in json.loads(target.read_text())["mcpServers"]
    assert any("mcp profile" in line for line in ctx.lines)


def test_cli_json(paths: HubPaths, capsys: pytest.CaptureFixture[str]) -> None:
    rc = mp.cmd_profile(
        Namespace(profile_command="add", name="code", server=["git"],
                  description="d", json=True),
        paths,
    )  # fmt: skip
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["servers"] == ["git"] and out["file"].endswith("code.claude.json")
    assert mp.cmd_profile(Namespace(profile_command="list", json=True), paths) == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows[0]["name"] == "code"
    rc = mp.cmd_profile(
        Namespace(profile_command="add", name="p", server=["db-prod-unguarded"],
                  description="", json=True),
        paths,
    )  # fmt: skip
    assert rc == 1
    assert "error" in json.loads(capsys.readouterr().out)
