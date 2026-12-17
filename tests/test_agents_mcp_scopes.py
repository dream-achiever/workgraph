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
    assert not any(c[0] == "claude" for c, _ in runner.calls)  # CLI never run
    data = _r(hub.home / ".claude.json")
    assert set(data["mcpServers"]) == {"fs"}
    projects = data["projects"]
    assert set(projects[str(known)]["mcpServers"]) == {"fmp-a", "fmp-b"}
    assert set(projects) == {str(known)}  # never-opened repo not added


def test_claude_local_scope_entries_removed_when_scope_goes(hub: HubPaths) -> None:
    known = _git_repo(hub.home / "work/known")
    _w(hub.home / ".claude.json", {"mcpServers": {}, "projects": {str(known): {}}})
    _scope(hub, ["~/work/*"])
    _sync(hub)
    data = _r(hub.home / ".claude.json")
    assert set(data["projects"][str(known)]["mcpServers"]) == {"fmp-a", "fmp-b"}
    (hub.agents_dir / "mcp-scopes.json").unlink()
    runner = FakeRunner()
    _sync(hub, runner)
    data = _r(hub.home / ".claude.json")
    assert data["projects"][str(known)]["mcpServers"] == {}
    assert {"fmp-a", "fmp-b"} <= set(data["mcpServers"])  # back in user scope
    assert not any(c[0] == "claude" for c, _ in runner.calls)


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


def test_full_claude_logout_breaks_nothing(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sync, scoped sync and uninstall work with no claude CLI at all.

    The developer keeps the CLI disabled/logged out: any `claude` call fails here.
    """
    from workgraph.agents.context import SyncContext
    from workgraph.agents.lifecycle import uninstall_hub

    monkeypatch.setattr("workgraph.agents.sync.shutil.which", lambda _n: None)

    class NoClaude(FakeRunner):
        def __call__(self, argv: list[str], **kw: Any) -> Any:
            if Path(argv[0]).name == "claude":
                raise AssertionError(f"claude CLI was run: {argv}")
            return super().__call__(argv, **kw)

    known = _git_repo(hub.home / "work/known")
    _w(hub.home / ".claude.json", {"mcpServers": {}, "projects": {str(known): {}}})
    _scope(hub, ["~/work/*"])
    report = run_sync(hub, run=NoClaude(), claude_bin=None, projects=False)
    assert not any("claude" in w.lower() for w in report.warnings)
    data = _r(hub.home / ".claude.json")
    assert set(data["mcpServers"]) == {"fs"}
    assert set(data["projects"][str(known)]["mcpServers"]) == {"fmp-a", "fmp-b"}

    uninstall_hub(SyncContext(hub, run=NoClaude()), ["claude"])
    assert _r(hub.home / ".claude.json")["mcpServers"] == {}


# ---- lazy servers (behind the mcp-lazy gateway) --------------------------------
GLOBAL_FILES = (
    (".cursor/mcp.json", "mcpServers"),
    (".gemini/settings.json", "mcpServers"),
    (".copilot/mcp-config.json", "mcpServers"),
    (".claude.json", "mcpServers"),
)


def _lazy(
    hub: HubPaths, patterns: list[str], projects: list[str] | None = None
) -> None:
    data: dict[str, Any] = {"lazy": patterns}
    if projects:
        data["scopes"] = [{"servers": ["fmp-*"], "projects": projects}]
    _w(hub.agents_dir / "mcp-scopes.json", data)


def _add_gateway(hub: HubPaths) -> None:
    reg = _r(hub.registry)
    reg["servers"]["mcp-lazy"] = {"command": "~/bin/lazy"}
    _w(hub.registry, reg)


def test_lazy_without_gateway_changes_nothing(hub: HubPaths) -> None:
    _lazy(hub, ["fmp-*"])
    _sync(hub)
    for rel, key in GLOBAL_FILES:
        assert {"fs", "fmp-a", "fmp-b"} <= set(_r(hub.home / rel)[key]), rel


def test_lazy_servers_leave_every_client_gateway_stays(hub: HubPaths) -> None:
    _w(hub.home / ".claude.json", {"mcpServers": {}})
    _sync(hub)  # today's state: fmp-a global everywhere
    _add_gateway(hub)
    _lazy(hub, ["fmp-*"])
    runner = FakeRunner()
    _sync(hub, runner)
    for rel, key in GLOBAL_FILES:
        names = set(_r(hub.home / rel)[key])
        assert "fmp-a" not in names, rel  # stdio: behind the gateway
        assert {"fs", "mcp-lazy", "fmp-b"} <= names, rel  # remote fmp-b stays direct
    codex = hub.home / ".codex/config.toml"
    if codex.exists():
        text = codex.read_text()
        assert "fmp-a" not in text and "mcp-lazy" in text
    assert not any(c[0] == "claude" for c, _ in runner.calls)


def test_lazy_removes_project_copies_scope_wrote(hub: HubPaths) -> None:
    repo = _git_repo(hub.home / "work/campaign")
    _w(hub.home / ".claude.json", {"mcpServers": {}, "projects": {str(repo): {}}})
    _scope(hub, ["~/work/*"])
    _sync(hub)
    assert set(_r(repo / ".cursor/mcp.json")["mcpServers"]) == {"fmp-a", "fmp-b"}
    _add_gateway(hub)
    _lazy(hub, ["fmp-*"], projects=["~/work/*"])
    _sync(hub)
    assert set(_r(repo / ".cursor/mcp.json")["mcpServers"]) == {"fmp-b"}
    claude = _r(hub.home / ".claude.json")
    assert set(claude["projects"][str(repo)]["mcpServers"]) == {"fmp-b"}
    assert "fmp-a" not in claude["mcpServers"]


def test_users_own_entry_with_a_lazy_name_stays(hub: HubPaths) -> None:
    _sync(hub)
    cursor = hub.home / ".cursor/mcp.json"
    data = _r(cursor)
    data["mcpServers"]["fmp-a"] = {"command": "/my/own/a"}
    _w(cursor, data)
    _add_gateway(hub)
    _lazy(hub, ["fmp-*"])
    _sync(hub)
    assert _r(cursor)["mcpServers"]["fmp-a"] == {"command": "/my/own/a"}


def test_dropping_lazy_brings_servers_back(hub: HubPaths) -> None:
    _add_gateway(hub)
    _lazy(hub, ["fmp-*"])
    _sync(hub)
    assert "fmp-a" not in _r(hub.home / ".cursor/mcp.json")["mcpServers"]
    (hub.agents_dir / "mcp-scopes.json").unlink()
    _sync(hub)
    assert "fmp-a" in _r(hub.home / ".cursor/mcp.json")["mcpServers"]


def test_lazy_names_and_idle(hub: HubPaths) -> None:
    from workgraph.agents.mcp_clients import load_registry
    from workgraph.agents.mcp_scopes import lazy_idle_s, lazy_names

    _lazy(hub, ["fmp-*", "mcp-lazy"])
    assert lazy_names(hub, load_registry(hub)) == set()  # no gateway yet
    _add_gateway(hub)
    assert lazy_names(hub, load_registry(hub)) == {"fmp-a"}  # not url, not itself
    assert lazy_idle_s(hub) == 600
    _w(hub.agents_dir / "mcp-scopes.json", {"lazy": ["x"], "lazy_idle_s": 5})
    assert lazy_idle_s(hub) == 60  # floor
