# SPDX-License-Identifier: Apache-2.0
"""Where the MCP surface reads its config and data (moved from
``workgraph.mcp.server``, ADR-0105). ``workgraph doctor`` imports these
without loading the MCP server and its FastMCP dependency; the server
re-exports them under their old names.
"""

from __future__ import annotations

import os
from pathlib import Path

from workgraph.config import AppConfig
from workgraph.framework import resolve_data_dir
from workgraph.platform import Platform, get_platform
from workgraph.watch import load_watch_config

__all__ = ["resolve_mcp_config_path", "resolve_mcp_data_dir"]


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
