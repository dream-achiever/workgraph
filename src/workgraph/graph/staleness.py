# SPDX-License-Identifier: Apache-2.0
"""Staleness checks for correlated cross-repo edges."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from workgraph.discovery.groups import RepoGroupStore
from workgraph.graph.store import CrossRepoEdgeStore

_MANIFEST_NAMES = ("pom.xml", "package.json", "pyproject.toml", "go.mod")
_CONFIG_SUFFIXES = (".properties", ".yml", ".yaml")
_SKIP = frozenset(
    {".git", "target", "node_modules", "graphify-out", ".codegraph", ".venv"}
)


def group_edges_stale(
    groups: RepoGroupStore,
    edges: CrossRepoEdgeStore,
    group_name: str,
) -> bool:
    """True when no edges exist or input files are newer than last correlate."""
    group = groups.get_by_name(group_name)
    if group is None:
        return True
    latest = edges.latest_computed_at(group.id)
    if latest is None:
        return True
    try:
        computed = datetime.fromisoformat(latest)
    except ValueError:
        return True
    if computed.tzinfo is not None:
        computed = computed.replace(tzinfo=None)
    newest = _newest_input_mtime(groups, group_name)
    if newest is None:
        return False
    return newest > computed.timestamp()


def _newest_input_mtime(groups: RepoGroupStore, group_name: str) -> float | None:
    members = groups.list_members(group_name)
    newest: float | None = None
    for m in members:
        try:
            root = Path(m.repo_key).expanduser().resolve()
        except OSError:
            continue
        if not root.is_dir():
            continue
        for name in _MANIFEST_NAMES:
            path = root / name
            if path.is_file():
                newest = _max_mtime(newest, path.stat().st_mtime)
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            if any(p in _SKIP for p in path.parts):
                continue
            if path.suffix.lower() in _CONFIG_SUFFIXES:
                newest = _max_mtime(newest, path.stat().st_mtime)
    return newest


def _max_mtime(current: float | None, value: float) -> float:
    return value if current is None else max(current, value)
