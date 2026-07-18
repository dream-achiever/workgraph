# SPDX-License-Identifier: Apache-2.0
"""stdio MCP server exposing ``workgraph_context`` only (Phase 1.5)."""

from __future__ import annotations

import os
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from workgraph.mcp.context import ContextError, ContextRequest, build_context


def create_mcp_server(*, config_path: Path | None = None) -> FastMCP:
    """Build the FastMCP app with a single tool."""
    mcp = FastMCP(
        "workgraph",
        instructions=(
            "Single-entry workgraph context for a Phase 1 repo_group. "
            "Fans out to codegraph/graphify CLIs (no PluginHost query verbs). "
            "No embeddings or LLM ranking."
        ),
    )

    @mcp.tool()
    def workgraph_context(
        query: str,
        active_file: str | None = None,
    ) -> str:
        """Cross-repo context for the caller's repo_group (lexical merge only).

        Resolves the Phase 1 group from ``active_file`` (or cwd / WORKGRAPH_GROUP).
        Fans out synchronously to each member's ``codegraph query|explore`` and
        ``graphify query`` CLIs. Every response states per-repo freshness
        (``as of <sha>``, STALE when indexes lag HEAD).
        """
        cfg = config_path
        if cfg is None:
            env_cfg = os.environ.get("WORKGRAPH_CONFIG")
            if env_cfg:
                cfg = Path(env_cfg)
        try:
            return build_context(
                ContextRequest(
                    query=query,
                    active_file=active_file,
                    config_path=cfg,
                )
            )
        except ContextError as exc:
            return f"error: {exc}"

    return mcp


def run_stdio(*, config_path: Path | None = None) -> None:
    """Run the MCP server on stdio (Cursor / Claude Code transport)."""
    create_mcp_server(config_path=config_path).run(transport="stdio")
