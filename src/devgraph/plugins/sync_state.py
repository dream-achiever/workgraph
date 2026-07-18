# SPDX-License-Identifier: Apache-2.0
"""Per-plugin last-successfully-synced commit SHA storage.

Distinct from discovery ``repositories`` fields (fingerprint / dirty /
last_seen_at), which track watcher observation — not confirmed plugin sync.

Keys use the same FS fingerprint as :func:`fingerprint_git_dir` when a git
dir is resolvable, so a repo move/rename that RepoStore adopts by fingerprint
does not orphan the sync SHA (Decision 020).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from workgraph.db import Database, utcnow_iso
from workgraph.discovery.models import fingerprint_git_dir, resolve_git_dir


class PluginSyncStateStore(Protocol):
    """Read/write last successful sync SHA for (repo identity, plugin)."""

    def get_last_synced_sha(self, repo_path: Path, plugin: str) -> str | None:
        """Return recorded SHA, or None if never successfully synced."""

    def set_last_synced_sha(self, repo_path: Path, plugin: str, sha: str) -> None:
        """Record SHA after a confirmed successful extract/update."""


@dataclass
class MemoryPluginSyncStateStore:
    """In-memory store for isolated plugin tests."""

    _data: dict[tuple[str, str], str] = field(default_factory=dict)

    def get_last_synced_sha(self, repo_path: Path, plugin: str) -> str | None:
        return self._data.get((_identity_key(repo_path), plugin))

    def set_last_synced_sha(self, repo_path: Path, plugin: str, sha: str) -> None:
        self._data[(_identity_key(repo_path), plugin)] = sha


class SqlitePluginSyncStateStore:
    """SQLite-backed :class:`PluginSyncStateStore` (migrations 3-4)."""

    def __init__(self, database: Database) -> None:
        self._db = database

    def get_last_synced_sha(self, repo_path: Path, plugin: str) -> str | None:
        rows = self._db.fetchall(
            """
            SELECT last_synced_sha FROM plugin_sync_state
            WHERE repo_key = ? AND plugin = ?
            """,
            (_identity_key(repo_path), plugin),
        )
        if not rows:
            return None
        return str(rows[0]["last_synced_sha"])

    def set_last_synced_sha(self, repo_path: Path, plugin: str, sha: str) -> None:
        now = utcnow_iso()
        self._db.execute(
            """
            INSERT INTO plugin_sync_state (
                repo_key, plugin, last_synced_sha, updated_at
            )
            VALUES (?, ?, ?, ?)
            ON CONFLICT(repo_key, plugin) DO UPDATE SET
                last_synced_sha = excluded.last_synced_sha,
                updated_at = excluded.updated_at
            """,
            (_identity_key(repo_path), plugin, sha, now),
        )


def _identity_key(repo_path: Path) -> str:
    """Stable sync-state key: git fingerprint when possible, else absolute path."""
    resolved = repo_path.expanduser().resolve()
    git_dir = resolve_git_dir(resolved)
    if git_dir is not None:
        try:
            return f"fp:{fingerprint_git_dir(git_dir)}"
        except OSError:
            pass
    return f"path:{resolved}"
