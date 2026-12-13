# SPDX-License-Identifier: Apache-2.0
"""MCP server tool wrappers: success and error paths of each tool, the
``tool_call_log`` rows they write, and the delegate / local-models / site
renderers. Every builder is faked; the data dir is tmp_path and no model,
runtime or network is reached."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.db import Database, Migrator
from workgraph.mcp import server
from workgraph.mcp.context import ContextError


@pytest.fixture
def mcp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    data = tmp_path / "data"
    cfg = tmp_path / "wg.toml"
    cfg.write_text(
        f'schema_version = 1\ndata_dir = "{data.as_posix()}"\n'
        "[stats]\nenabled = true\n"
    )
    monkeypatch.delenv("WORKGRAPH_DATA_DIR", raising=False)
    monkeypatch.delenv("WORKGRAPH_GROUP", raising=False)
    app = server.create_mcp_server(config_path=cfg)
    app.data = data  # type: ignore[attr-defined]
    return app


def _tool(app: Any, name: str) -> Any:
    return app._tool_manager.get_tool(name).fn


def _logged(data: Path) -> list[tuple[str, int]]:
    db = Database(data / "workgraph.sqlite3")
    Migrator(db).migrate()
    try:
        rows = db.fetchall("SELECT tool, ok FROM tool_call_log ORDER BY id")
        return [(str(r["tool"]), int(r["ok"])) for r in rows]
    finally:
        db.close()


# ------------------------------------------------------------------ config
def test_config_path_from_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WORKGRAPH_CONFIG", raising=False)
    assert server.resolve_mcp_config_path() is None
    monkeypatch.setenv("WORKGRAPH_CONFIG", str(tmp_path / "c.toml"))
    assert server.resolve_mcp_config_path() == tmp_path / "c.toml"
    explicit = tmp_path / "x.toml"
    assert server.resolve_mcp_config_path(explicit) == explicit


def test_cross_repo_marker() -> None:
    assert server._detect_cross_repo_hit("[cross_repo_edge source=edge_store x]")
    assert not server._detect_cross_repo_hit("## Coupled repos (source=edge_store)")


# ------------------------------------------------------------------ tools
def test_context_tool_ok_and_error(mcp: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Any] = []

    def ok(req: Any) -> str:
        seen.append(req)
        return "[cross_repo_edge source=edge_store a->b]"

    monkeypatch.setattr(server, "build_context", ok)
    out = _tool(mcp, "workgraph_context")(query="q", active_file="f.py", role="x")
    assert out.startswith("[cross_repo_edge") and seen[0].role == "x"

    def bad(req: Any) -> str:
        raise ContextError("no group")

    monkeypatch.setattr(server, "build_context", bad)
    assert _tool(mcp, "workgraph_context")(query="q") == "error: no group"
    assert sorted(_logged(mcp.data)) == [
        ("workgraph_context", 0),
        ("workgraph_context", 1),
    ]


def test_coupled_and_affected_errors(mcp: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*a: Any, **k: Any) -> str:
        raise KeyError("repo r")

    monkeypatch.setattr(server, "build_coupled_repos", boom)
    out = _tool(mcp, "workgraph_coupled_repos")(repo="r")
    assert out.startswith("error: ") and "repo r" in out
    monkeypatch.setenv("WORKGRAPH_GROUP", "g1")
    got: list[Any] = []

    def affected(req: Any, groups: Any) -> str:
        got.append(req)
        return "tests: a_test.py"

    monkeypatch.setattr(server, "build_affected_tests", affected)
    out = _tool(mcp, "workgraph_affected_tests")(repo="r", symbol="S")
    assert out == "tests: a_test.py" and got[0].group_name == "g1"
    monkeypatch.setattr(server, "build_affected_tests", boom)
    out = _tool(mcp, "workgraph_affected_tests")(repo="r", symbol="S", group="g2")
    assert out.startswith("error: ")
    assert sorted(t for t, _ in _logged(mcp.data)) == [
        "workgraph_affected_tests",
        "workgraph_affected_tests",
        "workgraph_coupled_repos",
    ]


def test_search_hub_error_and_bad_corpus(
    mcp: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents import hub_search

    def bad(*a: Any, **k: Any) -> Any:
        raise ValueError("empty query")

    monkeypatch.setattr(hub_search, "search", bad)
    search = _tool(mcp, "workgraph_search")
    assert search(pattern="", corpus="hub") == "error: empty query"
    assert "corpus must be 'repos' or 'hub'" in search(pattern="x", corpus="web")


def test_files_tool_ok_and_error(mcp: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    reqs: list[Any] = []
    monkeypatch.setattr(server, "build_files", lambda req: reqs.append(req) or "a/b.py")
    files = _tool(mcp, "workgraph_files")
    assert files(file_glob="*.py", repos=["r1"]) == "a/b.py"
    assert reqs[0].repos == ("r1",) and reqs[0].max_matches_per_repo == 50

    def bad(req: Any) -> str:
        raise ContextError("outside group")

    monkeypatch.setattr(server, "build_files", bad)
    assert files(file_glob="*.py") == "error: outside group"


def test_delegate_local_models_and_site_tools(
    mcp: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        server, "build_delegate", lambda kind, text, **k: f"{kind}:{text}"
    )
    assert _tool(mcp, "workgraph_delegate")(kind="summarise", text="t") == "summarise:t"
    monkeypatch.setattr(server, "build_local_models", lambda: "error: no runtime")
    assert _tool(mcp, "workgraph_local_models")() == "error: no runtime"
    monkeypatch.setattr(
        server, "build_site_explore", lambda q, **k: f"site {q} {k['host']} {k['k']}"
    )
    out = _tool(mcp, "workgraph_site_explore")(query="raft", host="h", k=3)
    assert out == "site raft h 3"
    assert sorted(_logged(mcp.data)) == [
        ("workgraph_delegate", 1),
        ("workgraph_local_models", 0),
        ("workgraph_site_explore", 1),
    ]


def test_log_failure_never_breaks_the_reply(
    mcp: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*a: Any, **k: Any) -> Any:
        raise RuntimeError("disk full")

    monkeypatch.setattr(server, "ToolCallLogStore", broken)
    monkeypatch.setattr(server, "build_files", lambda req: "ok")
    assert _tool(mcp, "workgraph_files")(file_glob="*") == "ok"


# ------------------------------------------------------------------ renderers
def test_build_delegate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from workgraph.agents.localmodels import delegate
    from workgraph.agents.localmodels.runtime import ModelRuntimeError

    hub = HubPaths(tmp_path)
    r = SimpleNamespace(
        model="q:9b", label="local-draft", unverified=["v1"], render=lambda: "BODY"
    )
    monkeypatch.setattr(delegate, "run", lambda p, kind, text, **k: r)
    out = server.build_delegate("summarise", "text", paths=hub)
    assert out.splitlines()[0] == (
        "workgraph_delegate kind=summarise model=q:9b source=local-model "
        "label=local-draft unverified=1"
    )
    assert out.endswith("\nBODY")
    r.model = ""
    assert "model=-" in server.build_delegate("draft", "t", paths=hub)

    def down(*a: Any, **k: Any) -> Any:
        raise ModelRuntimeError("runtime down")

    monkeypatch.setattr(delegate, "run", down)
    assert server.build_delegate("draft", "t", paths=hub) == "error: runtime down"


def test_build_local_models(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from workgraph.agents.localmodels import backend, manage

    hub = HubPaths(tmp_path)
    monkeypatch.setattr(backend, "make_runtime", lambda p: "rt")
    monkeypatch.setattr(manage, "status", lambda p, rt: {"runtime": rt, "models": []})
    out = server.build_local_models(hub)
    assert out.startswith("workgraph_local_models source=local-model\n")
    assert '"runtime": "rt"' in out

    def bad(p: Any, rt: Any) -> Any:
        raise OSError("socket gone")

    monkeypatch.setattr(manage, "status", bad)
    assert server.build_local_models(hub) == "error: socket gone"


def test_site_explore_goal_ranking_and_cover(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from workgraph.agents.study import siteindex_coverage, siteindex_query

    hub = HubPaths(tmp_path)
    rows = [
        {
            "title": "",
            "url": "https://u/1",
            "kind": "lesson",
            "tier": "intro",
            "snip": "s1",
            "goal_score": 0.9,
        },
    ]
    asked: list[int] = []
    monkeypatch.setattr(
        siteindex_query, "explore", lambda p, q, h, n: asked.append(n) or rows
    )
    monkeypatch.setattr(siteindex_coverage, "rank", lambda p, r, g: r)
    monkeypatch.setattr(server, "_goal_cover", lambda p, g, h: "goal x: 1/2\n")
    out = server.build_site_explore("q", goal="x", k=2, paths=hub)
    assert asked == [8]
    assert "goal x: 1/2" in out and "goal=0.9 https://u/1" in out
    assert "## https://u/1 [lesson, intro]" in out


def test_goal_only_handles_bad_config(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from workgraph.agents.study import config as cfgmod

    def bad(p: Any) -> Any:
        raise ValueError("broken toml")

    monkeypatch.setattr(cfgmod, "load", bad)
    assert server._goal_only(HubPaths(tmp_path)) is False


def test_run_stdio(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[Any] = []
    fake = SimpleNamespace(run=lambda transport: ran.append(transport))
    monkeypatch.setattr(server, "create_mcp_server", lambda config_path: fake)
    server.run_stdio()
    assert ran == ["stdio"]
