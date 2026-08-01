# SPDX-License-Identifier: Apache-2.0
"""Phase 5b blast-radius, coupled-repos, and PluginHost query verbs."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from workgraph.db import Database, Migrator
from workgraph.discovery.groups import RepoGroupStore, repo_key_for_path
from workgraph.graph.blast_radius import (
    BlastRadiusRequest,
    build_blast_radius,
    build_coupled_repos,
)
from workgraph.graph.models import EDGE_TYPE_CONFIG_REFERENCE
from workgraph.graph.store import CrossRepoEdgeStore
from workgraph.mcp.merge import Snippet, format_merged
from workgraph.plugins import PluginInfo, PluginManager
from workgraph.plugins.codegraph import CODEGRAPH_PLUGIN_NAME, CodeGraphPlugin
from workgraph.plugins.graphify import GRAPHIFY_PLUGIN_NAME, GraphifyPlugin
from workgraph.plugins.sync_state import MemoryPluginSyncStateStore
from workgraph.plugins.verbs import OP_EXPLORE, OP_IMPACT, OP_QUERY


class _FakeRunner:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def run(
        self, argv: list[str], *, timeout: float, cwd: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        del timeout, cwd
        self.calls.append(list(argv))
        if "impact" in argv:
            return subprocess.CompletedProcess(
                argv, 0, json.dumps({"symbol": "X", "affected": ["A"]}), ""
            )
        if "query" in argv and "codegraph" in argv[0]:
            return subprocess.CompletedProcess(
                argv, 0, json.dumps([{"node": {"name": "X"}, "score": 1}]), ""
            )
        if "explore" in argv:
            return subprocess.CompletedProcess(argv, 0, "explore body", "")
        if "graphify" in argv[0] and "query" in argv:
            return subprocess.CompletedProcess(argv, 0, "NODE X", "")
        return subprocess.CompletedProcess(argv, 1, "", "nope")


def _real_git(path: Path) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init"], cwd=path, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "t@t.com"],
        cwd=path,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "t"],
        cwd=path,
        check=True,
        capture_output=True,
    )
    (path / "README").write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "add", "README"], cwd=path, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init"],
        cwd=path,
        check=True,
        capture_output=True,
    )
    return path.resolve()


def test_format_merged_marks_edge_store_provenance() -> None:
    text = format_merged(
        group_name="g",
        freshness_lines=["a as of abc"],
        snippets=[
            Snippet("a", "codegraph", "cli hit", 1.0),
            Snippet("a", "cross_repo_edge", "edge hit supported.clients", 2.0),
        ],
        query="supported.clients",
    )
    assert "source=edge_store" in text
    assert "source=cli" in text
    assert "[cross_repo_edge source=edge_store" in text
    assert "[codegraph source=cli" in text


def test_codegraph_plugin_query_explore_impact_verbs() -> None:
    runner = _FakeRunner()
    plugin = CodeGraphPlugin(
        binary=Path("codegraph"), timeout_seconds=30.0, runner=runner
    )
    mgr = PluginManager()
    mgr.register(
        PluginInfo(name=CODEGRAPH_PLUGIN_NAME, command=("codegraph",), enabled=True)
    )
    mgr.set_host(CODEGRAPH_PLUGIN_NAME, plugin)
    info = mgr.get(CODEGRAPH_PLUGIN_NAME)
    q = plugin.invoke(
        info,
        OP_QUERY,
        {"path": "/r", "query": "Feign", "json": True, "limit": 8},
    )
    assert q["ok"] is True
    assert any("query" in c for c in runner.calls)
    ex = plugin.invoke(
        info, OP_EXPLORE, {"path": "/r", "query": "Feign", "max_files": 4}
    )
    assert ex["ok"] is True
    imp = plugin.invoke(
        info, OP_IMPACT, {"path": "/r", "symbol": "Feign", "json": True, "depth": 2}
    )
    assert imp["ok"] is True
    assert any("impact" in c for c in runner.calls)


def test_graphify_plugin_query_verb() -> None:
    runner = _FakeRunner()
    plugin = GraphifyPlugin(
        binary=Path("graphify"),
        sync_state=MemoryPluginSyncStateStore(),
        timeout_seconds=30.0,
        runner=runner,
    )
    info = PluginInfo(name=GRAPHIFY_PLUGIN_NAME, command=("graphify",), enabled=True)
    result = plugin.invoke(
        info, OP_QUERY, {"path": "/tmp", "query": "Feign", "budget": 100}
    )
    assert result["ok"] is True
    assert any("query" in c for c in runner.calls)


def test_blast_radius_and_coupled_repos(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    dps = _real_git(tmp_path / "campaign-dps")
    binder = _real_git(tmp_path / "binder")
    # Investigation 037: mixed CODEOWNERS presence — dps has one, binder
    # doesn't — to exercise both branches of the new Ownership section.
    (dps / "CODEOWNERS").write_text("* @dps-owner\n", encoding="utf-8")
    for repo in (dps, binder):
        sha = subprocess.check_output(
            ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
        ).strip()
        gdir = repo / "graphify-out"
        gdir.mkdir()
        (gdir / "graph.json").write_text(
            json.dumps({"built_at_commit": sha}), encoding="utf-8"
        )

    db = Database(data / "workgraph.sqlite3")
    Migrator(db).migrate()
    groups = RepoGroupStore(db)
    edges = CrossRepoEdgeStore(db)
    groups.create("campaign")
    groups.add_member("campaign", repo_key_for_path(dps))
    groups.add_member("campaign", repo_key_for_path(binder))
    group = groups.get_by_name("campaign")
    assert group is not None
    edges.replace_group_edges(
        group.id,
        [
            (
                EDGE_TYPE_CONFIG_REFERENCE,
                str(dps),
                "supported.clients=binder",
                str(binder),
                "binder",
                1.0,
                {"key": "supported.clients"},
            )
        ],
    )

    runner = _FakeRunner()
    text = build_blast_radius(
        BlastRadiusRequest(
            repo="campaign-dps",
            symbol="RecommendationApiFeignClient",
            group_name="campaign",
        ),
        groups=groups,
        edges_store=edges,
        runner=runner,
    )
    assert "workgraph_blast_radius" in text
    assert "source=cli" in text
    assert "source=edge_store" in text
    assert "supported.clients" in text
    assert any("impact" in c for c in runner.calls)
    # Investigation 037: seed (has CODEOWNERS) resolves; neighbor (doesn't)
    # gets the explicit "not found" line, not a silent gap.
    assert "## Ownership (source=local_file)" in text
    assert "[ownership source=local_file owner=@dps-owner]" in text
    assert "(no CODEOWNERS found)" in text

    coupled = build_coupled_repos(
        repo="campaign-dps",
        group_name="campaign",
        groups=groups,
        edges_store=edges,
    )
    assert "workgraph_coupled_repos" in text or "workgraph_coupled_repos" in coupled
    assert "source=edge_store" in coupled
    assert "### binder" in coupled
    assert "## Ownership (source=local_file)" in coupled
    assert "[ownership source=local_file owner=@dps-owner]" in coupled
    assert "(no CODEOWNERS found)" in coupled
    db.close()


def test_blast_unknown_repo(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    db = Database(data / "workgraph.sqlite3")
    Migrator(db).migrate()
    groups = RepoGroupStore(db)
    edges = CrossRepoEdgeStore(db)
    groups.create("campaign")
    with pytest.raises(KeyError, match="not in group"):
        build_blast_radius(
            BlastRadiusRequest(repo="missing", symbol="X", group_name="campaign"),
            groups=groups,
            edges_store=edges,
            runner=_FakeRunner(),
        )
    db.close()
