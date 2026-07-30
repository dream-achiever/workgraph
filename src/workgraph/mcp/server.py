# SPDX-License-Identifier: Apache-2.0
"""stdio MCP server — context, blast/coupled, affected-tests, search tools."""

from __future__ import annotations

import os
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from workgraph.config import AppConfig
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
from workgraph.mcp.search import SearchRequest, build_search
from workgraph.platform import Platform, get_platform
from workgraph.watch import load_watch_config


def resolve_mcp_config_path(config_path: Path | None = None) -> Path | None:
    """Config path the MCP surface would load: explicit override, else the
    ``WORKGRAPH_CONFIG`` env var, else ``None`` (``load_watch_config`` then
    falls back to cwd ``.workgraph.toml`` or defaults). Mirrors
    ``create_mcp_server``'s own ``_cfg()`` exactly — pulled out to a public
    function so ``workgraph doctor`` (R17) can reuse the real resolution
    logic instead of reimplementing it and risking drift.
    """
    if config_path is not None:
        return config_path
    env_cfg = os.environ.get("WORKGRAPH_CONFIG")
    return Path(env_cfg) if env_cfg else None


def resolve_mcp_data_dir(
    config_path: Path | None = None,
    *,
    platform: Platform | None = None,
) -> tuple[AppConfig, Path | None, Path]:
    """Resolve ``(config, effective_config_path, data_dir)`` exactly as the
    MCP server's ``_open()`` does: config-file/env resolution, then the
    ``WORKGRAPH_DATA_DIR`` env override on top. Shared with ``workgraph
    doctor`` for the same reason as :func:`resolve_mcp_config_path`.

    ``platform`` defaults to :func:`get_platform` (production). Callers that
    already hold an injected :class:`Platform` (notably ``run_doctor``) must
    pass it through so the MCP surface resolves the same default ``data_dir``
    as CLI/daemon — otherwise an injected non-host OS produces a spurious
    split-brain (R23).
    """
    cfg = resolve_mcp_config_path(config_path)
    config = load_watch_config(cfg)
    data_dir = resolve_data_dir(config, platform or get_platform())
    env_data = os.environ.get("WORKGRAPH_DATA_DIR")
    if env_data:
        data_dir = Path(env_data).expanduser().resolve()
    return config, cfg, data_dir


def create_mcp_server(*, config_path: Path | None = None) -> FastMCP:
    """Build the FastMCP app with Phase 5-9 tools."""
    mcp = FastMCP(
        "workgraph",
        instructions=(
            "Cross-repo workgraph tools for a Phase 1 repo_group. "
            "Uses PluginHost query verbs (ADR-0024) over codegraph/graphify "
            "for ranked context/blast, plus in-process workgraph_search for "
            "exhaustive pattern matches (source=local_scan). No embeddings "
            "or LLM ranking. Provenance: source=cli | source=edge_store | "
            "source=local_scan (VISION Principle 7 / ADR-0030)."
        ),
    )

    def _cfg() -> Path | None:
        return resolve_mcp_config_path(config_path)

    def _open() -> tuple[
        Database, RepoGroupStore, CrossRepoEdgeStore, DatasourceStore, EnvironmentStore
    ]:
        _config, _cfg_path, data_dir = resolve_mcp_data_dir(config_path)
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

    @mcp.tool()
    def workgraph_search(
        pattern: str,
        regex: bool = False,
        active_file: str | None = None,
        file_glob: str | None = None,
        repos: list[str] | None = None,
        max_matches_per_repo: int = 50,
        context_lines: int = 0,
    ) -> str:
        """Exhaustive, deterministic pattern search across the caller's repo_group.

        In-process walk (not PluginHost). Does not rank or budget-merge hits —
        returns line-numbered matches up to ``max_matches_per_repo`` with an
        explicit omitted count. Provenance: ``source=local_scan`` (ADR-0030).
        """
        try:
            return build_search(
                SearchRequest(
                    pattern=pattern,
                    regex=regex,
                    active_file=active_file,
                    file_glob=file_glob,
                    repos=tuple(repos) if repos else None,
                    max_matches_per_repo=max_matches_per_repo,
                    context_lines=context_lines,
                    config_path=_cfg(),
                )
            )
        except ContextError as exc:
            return f"error: {exc}"

    return mcp


def run_stdio(*, config_path: Path | None = None) -> None:
    """Run the MCP server on stdio (Cursor / Claude Code transport)."""
    create_mcp_server(config_path=config_path).run(transport="stdio")
