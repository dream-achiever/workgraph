# SPDX-License-Identifier: Apache-2.0
"""MCP servers scoped to some projects (``~/.agents/mcp-scopes.json``)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths, run_sync
from workgraph.agents.client_table import _parse
from workgraph.agents.mcp_scopes import state_path


class FakeRunner:
    """Records claude calls (with their cwd); runs git for real."""

    def __init__(self) -> None:
        self.calls: list[tuple[list[str], str | None]] = []

    def __call__(self, argv: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        argv = list(argv)
        if argv[0] == "git":
            return subprocess.run(
                argv, capture_output=True, text=True, check=False, **kw
            )
        self.calls.append((argv, kw.get("cwd")))
        return subprocess.CompletedProcess(argv, 0, "", "")


def _w(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n")


def _r(path: Path) -> Any:
    return json.loads(path.read_text())


def _git_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    return path


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "workgraph.agents.mcp_clients.SYSTEM_APPLICATIONS", tmp_path / "no-apps"
    )
    monkeypatch.setattr("workgraph.agents.sync.shutil.which", lambda _n: None)


@pytest.fixture
def hub(tmp_path: Path) -> HubPaths:
    paths = HubPaths(tmp_path / "home")
    _w(
        paths.registry,
        {
            "servers": {
                "fs": {"command": "~/bin/fs"},
                "fmp-a": {"command": "~/bin/a"},
                "fmp-b": {"url": "https://b.example/mcp"},
            }
        },
    )
    _w(paths.projects_config, {"roots": []})
    return paths


def _scope(hub: HubPaths, projects: list[str]) -> None:
    _w(
        hub.agents_dir / "mcp-scopes.json",
        {"scopes": [{"servers": ["fmp-*"], "projects": projects}]},
    )


def _sync(hub: HubPaths, runner: FakeRunner | None = None, **kw: Any) -> Any:
    kw.setdefault("projects", False)
    return run_sync(hub, run=runner or FakeRunner(), claude_bin="claude", **kw)


def test_without_scopes_file_nothing_changes(hub: HubPaths) -> None:
    _sync(hub)
    assert set(_r(hub.home / ".cursor/mcp.json")["mcpServers"]) == {
        "fs",
        "fmp-a",
        "fmp-b",
    }
    assert not state_path(hub).exists()


def test_scoped_servers_go_to_repos_not_global(hub: HubPaths) -> None:
    repo = _git_repo(hub.home / "work/campaign")
    (hub.home / "work/notes").mkdir()  # not a git repo: ignored
    _scope(hub, ["~/work/*"])
    _sync(hub)

    for rel, key in (
        (".cursor/mcp.json", "mcpServers"),
        (".gemini/settings.json", "mcpServers"),
    ):
        assert set(_r(hub.home / rel)[key]) == {"fs"}, rel
        assert set(_r(repo / rel)[key]) == {"fmp-a", "fmp-b"}, rel
    assert set(_r(repo / ".vscode/mcp.json")["servers"]) == {"fmp-a", "fmp-b"}
    # Clients without a project config keep everything global.
    assert {"fmp-a", "fmp-b"} <= set(
        _r(hub.home / ".copilot/mcp-config.json")["mcpServers"]
    )
    assert not (hub.home / "work/notes/.cursor").exists()
    exclude = (repo / ".git/info/exclude").read_text().splitlines()
    assert "/.cursor/mcp.json" in exclude and "/.vscode/mcp.json" in exclude
    status = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain"],
        capture_output=True,
        text=True,
    ).stdout
    assert status == ""
    assert str(repo / ".cursor/mcp.json") in _r(state_path(hub))["files"]


def test_hub_copy_leaves_global_but_users_own_entry_stays(hub: HubPaths) -> None:
    _git_repo(hub.home / "work/campaign")
    _sync(hub)  # today's state: fmp-* global everywhere
    cursor = hub.home / ".cursor/mcp.json"
    data = _r(cursor)
    data["mcpServers"]["fmp-b"] = {"url": "https://mine.example/mcp"}  # user's own
    _w(cursor, data)
    _scope(hub, ["~/work/*"])
    _sync(hub)
    servers = _r(cursor)["mcpServers"]
    assert "fmp-a" not in servers
    assert servers["fmp-b"] == {"url": "https://mine.example/mcp"}


def test_tracked_project_file_keeps_that_client_global(hub: HubPaths) -> None:
    repo = _git_repo(hub.home / "work/campaign")
    _w(repo / ".cursor/mcp.json", {"mcpServers": {"team": {"command": "t"}}})
    subprocess.run(["git", "-C", str(repo), "add", ".cursor/mcp.json"], check=True)
    _scope(hub, ["~/work/*"])
    _sync(hub)
    assert {"fmp-a", "fmp-b"} <= set(_r(hub.home / ".cursor/mcp.json")["mcpServers"])
    assert _r(repo / ".cursor/mcp.json") == {"mcpServers": {"team": {"command": "t"}}}
    assert set(_r(repo / ".vscode/mcp.json")["servers"]) == {"fmp-a", "fmp-b"}


def test_claude_uses_local_scope_in_known_repos_only(hub: HubPaths) -> None:
    known = _git_repo(hub.home / "work/known")
    _git_repo(hub.home / "work/never-opened")
    _w(hub.home / ".claude.json", {"mcpServers": {}, "projects": {str(known): {}}})
    _scope(hub, ["~/work/*"])
    runner = FakeRunner()
    _sync(hub, runner)
    claude = [(c, cwd) for c, cwd in runner.calls if c[0] == "claude"]
    user_adds = [
        c[5]
        for c, _ in claude
        if c[1:4] == ["mcp", "add-json", "-s"] and c[4] == "user"
    ]
    local = [
        (c[5], cwd)
        for c, cwd in claude
        if c[1:4] == ["mcp", "add-json", "-s"] and c[4] == "local"
    ]
    assert user_adds == ["fs"]
    assert sorted(local) == [("fmp-a", str(known)), ("fmp-b", str(known))]


def test_removing_the_scope_takes_project_copies_back(hub: HubPaths) -> None:
    repo = _git_repo(hub.home / "work/campaign")
    _scope(hub, ["~/work/*"])
    _sync(hub)
    (hub.agents_dir / "mcp-scopes.json").unlink()
    _sync(hub)
    assert _r(repo / ".cursor/mcp.json")["mcpServers"] == {}
    assert {"fmp-a", "fmp-b"} <= set(_r(hub.home / ".cursor/mcp.json")["mcpServers"])
    assert _r(state_path(hub))["files"] == []


def test_repo_hiding_leaves_scoped_files_in_place(hub: HubPaths) -> None:
    repo = _git_repo(hub.home / "work/campaign")
    _w(hub.projects_config, {"roots": [str(hub.home / "work")]})
    _scope(hub, ["~/work/*"])
    _sync(hub, projects=True)
    _sync(hub, projects=True)  # second scan sees the files sync wrote
    assert set(_r(repo / ".cursor/mcp.json")["mcpServers"]) == {"fmp-a", "fmp-b"}
    assert not (hub.projects_dir / "campaign/files/.cursor/mcp.json").exists()


@pytest.mark.parametrize("bad", ["/abs/mcp.json", "~/x.json", "../up.json", ""])
def test_project_path_must_be_repo_relative(bad: str) -> None:
    raw = {
        "installed": ".demo",
        "mcp": {
            "path": "x.json",
            "key": "s",
            "template": "vscode-like",
            "project_path": bad,
        },
    }
    with pytest.raises(ValueError, match="project_path"):
        _parse("demo", raw, "test")


def test_symlinked_project_dir_is_never_written_through(hub: HubPaths) -> None:
    repo = _git_repo(hub.home / "work/campaign")
    target = hub.home / "elsewhere"
    target.mkdir()
    _w(target / "mcp.json", {"servers": {}})
    (repo / ".vscode").symlink_to(target)
    _scope(hub, ["~/work/*"])
    report = _sync(hub)
    assert _r(target / "mcp.json") == {"servers": {}}
    assert any("symlink" in w for w in report.warnings)
