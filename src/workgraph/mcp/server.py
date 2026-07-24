# SPDX-License-Identifier: Apache-2.0
"""stdio MCP server — context, blast/coupled, affected-tests tools."""

from __future__ import annotations

import os
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from workgraph.db import Database, Migrator
from workgraph.discovery.environments import EnvironmentStore
from workgraph.discovery.groups import RepoGroupStore
from workgraph.framework import resolve_data_dir
from workgraph.graph.affected_tests import build_affected_tests
from workgraph.graph.blast_radius import (
    BlastRadiusRequest,
    build_blast_radius,
    build_coupled_repos,
)
from workgraph.graph.store import CrossRepoEdgeStore, DatasourceStore
from workgraph.mcp.context import ContextError, ContextRequest, build_context
from workgraph.platform import get_platform
from workgraph.watch import load_watch_config


def create_mcp_server(*, config_path: Path | None = None) -> FastMCP:
    """Build the FastMCP app with Phase 5-9 tools."""
    mcp = FastMCP(
        "workgraph",
        instructions=(
            "Cross-repo workgraph tools for a Phase 1 repo_group. "
            "Uses PluginHost query verbs (ADR-0024) over codegraph/graphify. "
            "No embeddings or LLM ranking. Responses mark source=cli vs "
            "source=edge_store (VISION Principle 7)."
        ),
    )

    def _cfg() -> Path | None:
        cfg = config_path
        if cfg is None:
            env_cfg = os.environ.get("WORKGRAPH_CONFIG")
            if env_cfg:
                cfg = Path(env_cfg)
        return cfg

    def _open() -> tuple[
        Database, RepoGroupStore, CrossRepoEdgeStore, DatasourceStore, EnvironmentStore
    ]:
        cfg = _cfg()
        config = load_watch_config(cfg)
        data_dir = resolve_data_dir(config, get_platform())
        env_data = os.environ.get("WORKGRAPH_DATA_DIR")
        if env_data:
            data_dir = Path(env_data).expanduser().resolve()
        db = Database(data_dir / "workgraph.sqlite3")
        Migrator(db).migrate()
        return (
            db,
            RepoGroupStore(db),
            CrossRepoEdgeStore(db),
            DatasourceStore(db),
            EnvironmentStore(db),
        )

    @mcp.tool()
    def workgraph_context(
        query: str,
        active_file: str | None = None,
    ) -> str:
        """Cross-repo context for the caller's repo_group (edge-aware merge).

        Resolves the Phase 1 group from ``active_file`` (or cwd / WORKGRAPH_GROUP).
        Fans out via PluginHost verbs to coupled members. Freshness stamps and
        ``source=cli`` / ``source=edge_store`` provenance on every snippet.
        """
        try:
            return build_context(
                ContextRequest(
                    query=query,
                    active_file=active_file,
                    config_path=_cfg(),
                )
            )
        except ContextError as exc:
            return f"error: {exc}"

    @mcp.tool()
    def workgraph_blast_radius(
        repo: str,
        symbol: str,
        group: str | None = None,
    ) -> str:
        """In-repo CodeGraph impact plus cross_repo_edges hops for ``repo``:``symbol``.

        Marks in-repo results ``source=cli`` and edge hops ``source=edge_store``.
        """
        db, groups, edges, datasources, environments = _open()
        try:
            # ADR-0032 "generation pinning" (mechanism a): pin every DB read
            # in this call to one point-in-time snapshot, so a concurrent
            # correlate_group publish mid-call cannot mix generations across
            # the group/edges reads inside build_blast_radius. datasources/
            # environments carry no generation column (Surface B), but
            # reading them inside the same block keeps the whole response
            # to one point-in-time view regardless.
            with db.read_transaction():
                return build_blast_radius(
                    BlastRadiusRequest(
                        repo=repo,
                        symbol=symbol,
                        group_name=group or os.environ.get("WORKGRAPH_GROUP") or None,
                        config_path=_cfg(),
                    ),
                    groups=groups,
                    edges_store=edges,
                    datasource_store=datasources,
                    environment_store=environments,
                )
        except (KeyError, ValueError, OSError) as exc:
            return f"error: {exc}"
        finally:
            db.close()

    @mcp.tool()
    def workgraph_coupled_repos(
        repo: str,
        group: str | None = None,
    ) -> str:
        """List repos coupled to ``repo`` via cross_repo_edges or a shared
        datasource (source=edge_store either way; ADR-0032 Surface B).
        """
        db, groups, edges, datasources, environments = _open()
        try:
            # ADR-0032 "generation pinning" (mechanism a): pin every DB read
            # in this call to one point-in-time snapshot, so a concurrent
            # correlate_group publish mid-call cannot mix generations across
            # the two cross_repo_edges reads inside build_coupled_repos.
            # datasources/environments carry no generation column, but
            # reading them inside the same block keeps the whole response
            # to one point-in-time view regardless (same reasoning as
            # workgraph_blast_radius).
            with db.read_transaction():
                return build_coupled_repos(
                    repo=repo,
                    group_name=group or os.environ.get("WORKGRAPH_GROUP") or None,
                    groups=groups,
                    edges_store=edges,
                    datasource_store=datasources,
                    environment_store=environments,
                )
        except (KeyError, ValueError, OSError) as exc:
            return f"error: {exc}"
        finally:
            db.close()

    @mcp.tool()
    def workgraph_affected_tests(
        repo: str,
        symbol: str,
        group: str | None = None,
    ) -> str:
        """Recommend in-repo tests affected by changing ``repo``:``symbol``.

        Uses CodeGraph ``impact`` (source=cli). Does not run tests.
        """
        db, groups, _edges, _datasources, _environments = _open()
        try:
            return build_affected_tests(
                BlastRadiusRequest(
                    repo=repo,
                    symbol=symbol,
                    group_name=group or os.environ.get("WORKGRAPH_GROUP") or None,
                    config_path=_cfg(),
                ),
                groups=groups,
            )
        except (KeyError, ValueError, OSError) as exc:
            return f"error: {exc}"
        finally:
            db.close()

    return mcp


def run_stdio(*, config_path: Path | None = None) -> None:
    """Run the MCP server on stdio (Cursor / Claude Code transport)."""
    create_mcp_server(config_path=config_path).run(transport="stdio")
