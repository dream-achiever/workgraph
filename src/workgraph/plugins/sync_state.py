# SPDX-License-Identifier: Apache-2.0
"""Per-plugin last-successfully-synced commit SHA storage.

Distinct from discovery ``repositories`` fields (fingerprint / dirty /
last_seen_at), which track watcher observation — not confirmed plugin sync.

Keys use the same FS fingerprint as :func:`fingerprint_git_dir` when a git
dir is resolvable, so a repo move/rename that RepoStore adopts by fingerprint
does not orphan the sync SHA (Decision 020).

The fingerprint is ``device:inode`` and macOS gives a volume another device
number after a restart. The SQLite store therefore also accepts a row with the
same inode and another device; without that, every repo was updated again after
every restart (ADR-0114).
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
        key = _identity_key(repo_path)
        rows = self._db.fetchall(
            """
            SELECT last_synced_sha FROM plugin_sync_state
            WHERE (repo_key = ? OR repo_key LIKE ?) AND plugin = ?
            ORDER BY updated_at DESC, rowid DESC
            LIMIT 1
            """,
            (key, _any_device(key), plugin),
        )
        if not rows:
            return None
        return str(rows[0]["last_synced_sha"])

    def set_last_synced_sha(self, repo_path: Path, plugin: str, sha: str) -> None:
        now = utcnow_iso()
        key = _identity_key(repo_path)
        self._db.execute(
            "DELETE FROM plugin_sync_state "
            "WHERE repo_key LIKE ? AND repo_key != ? AND plugin = ?",
            (_any_device(key), key, plugin),
        )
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
            (key, plugin, sha, now),
        )


def _any_device(key: str) -> str:
    """LIKE pattern for ``key``'s inode on any device number. A ``path:`` key
    has no device: the pattern then matches nothing."""
    return f"fp:%:{key.rpartition(':')[2]}" if key.startswith("fp:") else ""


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
