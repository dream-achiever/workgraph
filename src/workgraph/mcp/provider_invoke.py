# SPDX-License-Identifier: Apache-2.0
"""Invoke shared PluginHost query verbs for MCP orchestration (ADR-0024)."""

from __future__ import annotations

from pathlib import Path

from workgraph.plugins import PluginInfo, PluginManager
from workgraph.plugins.codegraph import CODEGRAPH_PLUGIN_NAME, CodeGraphPlugin
from workgraph.plugins.graphify import GRAPHIFY_PLUGIN_NAME, GraphifyPlugin
from workgraph.plugins.process import ProcessRunner, SubprocessRunner
from workgraph.plugins.sync_state import MemoryPluginSyncStateStore
from workgraph.plugins.verbs import OP_EXPLORE, OP_QUERY


def build_query_manager(
    *,
    runner: ProcessRunner | None = None,
    codegraph_binary: str = "codegraph",
    graphify_binary: str = "graphify",
    timeout_seconds: float = 60.0,
) -> PluginManager:
    """Ephemeral manager with CodeGraph + Graphify hosts (query verbs only)."""
    run = runner or SubprocessRunner()
    cg = CodeGraphPlugin(
        binary=Path(codegraph_binary),
        timeout_seconds=timeout_seconds,
        runner=run,
    )
    gy = GraphifyPlugin(
        binary=Path(graphify_binary),
        sync_state=MemoryPluginSyncStateStore(),
        timeout_seconds=timeout_seconds,
        runner=run,
    )
    mgr = PluginManager()
    mgr.register(
        PluginInfo(name=CODEGRAPH_PLUGIN_NAME, command=(str(cg.binary),), enabled=True)
    )
    mgr.register(
        PluginInfo(name=GRAPHIFY_PLUGIN_NAME, command=(str(gy.binary),), enabled=True)
    )
    mgr.set_host(CODEGRAPH_PLUGIN_NAME, cg)
    mgr.set_host(GRAPHIFY_PLUGIN_NAME, gy)
    return mgr


def invoke_codegraph_query(
    mgr: PluginManager,
    path: Path,
    *,
    query: str,
    timeout: float,
) -> dict[str, object]:
    return mgr.invoke(
        CODEGRAPH_PLUGIN_NAME,
        OP_QUERY,
        {
            "path": str(path),
            "query": query,
            "json": True,
            "limit": 8,
            "timeout_seconds": timeout,
        },
    )


def invoke_codegraph_explore(
    mgr: PluginManager,
    path: Path,
    *,
    query: str,
    timeout: float,
) -> dict[str, object]:
    return mgr.invoke(
        CODEGRAPH_PLUGIN_NAME,
        OP_EXPLORE,
        {
            "path": str(path),
            "query": query,
            "max_files": 4,
            "timeout_seconds": timeout,
        },
    )


def invoke_graphify_query(
    mgr: PluginManager,
    path: Path,
    *,
    query: str,
    timeout: float,
) -> dict[str, object]:
    return mgr.invoke(
        GRAPHIFY_PLUGIN_NAME,
        OP_QUERY,
        {
            "path": str(path),
            "query": query,
            "budget": 1200,
            "timeout_seconds": timeout,
        },
    )
