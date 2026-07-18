# SPDX-License-Identifier: Apache-2.0
"""SQLite persistence for discovered repositories."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from workgraph.db import Database, utcnow_iso
from workgraph.discovery.models import DiscoveredRepo, Repository, RepoStatus


class RepoStore:
    """CRUD for the ``repositories`` table."""

    def __init__(self, database: Database) -> None:
        self._db = database

    def upsert_discovered(self, discovered: DiscoveredRepo) -> Repository:
        """Insert or refresh an active repository at ``discovered.path``."""
        now = utcnow_iso()
        existing = self.get_by_path(discovered.path)
        if existing is not None:
            self._db.execute(
                """
                UPDATE repositories
                SET git_dir = ?, fingerprint = ?, status = ?, last_seen_at = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    str(discovered.git_dir),
                    discovered.fingerprint,
                    RepoStatus.ACTIVE.value,
                    now,
                    now,
                    existing.id,
                ),
            )
            return self.get(existing.id)

        # Relocated: same fingerprint was missing → adopt new path.
        missing = self.find_missing_by_fingerprint(discovered.fingerprint)
        if missing is not None:
            self._db.execute(
                """
                UPDATE repositories
                SET path = ?, git_dir = ?, status = ?, last_seen_at = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    str(discovered.path),
                    str(discovered.git_dir),
                    RepoStatus.ACTIVE.value,
                    now,
                    now,
                    missing.id,
                ),
            )
            return self.get(missing.id)

        repo_id = str(uuid4())
        self._db.execute(
            """
            INSERT INTO repositories (
                id, path, git_dir, fingerprint, status, dirty,
                last_seen_at, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?)
            """,
            (
                repo_id,
                str(discovered.path),
                str(discovered.git_dir),
                discovered.fingerprint,
                RepoStatus.ACTIVE.value,
                now,
                now,
                now,
            ),
        )
        return self.get(repo_id)

    def mark_missing(self, repo_id: str) -> None:
        """Mark a repository missing (deleted or unreadable)."""
        now = utcnow_iso()
        self._db.execute(
            """
            UPDATE repositories
            SET status = ?, updated_at = ?, dirty = 0
            WHERE id = ?
            """,
            (RepoStatus.MISSING.value, now, repo_id),
        )

    def set_dirty(self, repo_id: str, dirty: bool) -> None:
        """Set the dirty flag used when a sync is already running."""
        self._db.execute(
            "UPDATE repositories SET dirty = ?, updated_at = ? WHERE id = ?",
            (1 if dirty else 0, utcnow_iso(), repo_id),
        )

    def get(self, repo_id: str) -> Repository:
        """Fetch by id."""
        rows = self._db.fetchall("SELECT * FROM repositories WHERE id = ?", (repo_id,))
        if not rows:
            raise KeyError(repo_id)
        return _row_to_repo(rows[0])

    def get_by_path(self, path: Path) -> Repository | None:
        """Fetch by canonical path."""
        rows = self._db.fetchall(
            "SELECT * FROM repositories WHERE path = ?", (str(path.resolve()),)
        )
        if not rows:
            # also try non-resolved for tests that insert raw paths
            rows = self._db.fetchall(
                "SELECT * FROM repositories WHERE path = ?", (str(path),)
            )
        if not rows:
            return None
        return _row_to_repo(rows[0])

    def find_missing_by_fingerprint(self, fingerprint: str) -> Repository | None:
        """Find a missing repo with the same FS fingerprint (move/rename)."""
        rows = self._db.fetchall(
            """
            SELECT * FROM repositories
            WHERE fingerprint = ? AND status = ?
            ORDER BY updated_at DESC
            LIMIT 1
            """,
            (fingerprint, RepoStatus.MISSING.value),
        )
        if not rows:
            return None
        return _row_to_repo(rows[0])

    def list_repos(self, *, status: RepoStatus | None = None) -> list[Repository]:
        """List repositories, optionally filtered by status."""
        if status is None:
            rows = self._db.fetchall("SELECT * FROM repositories ORDER BY path")
        else:
            rows = self._db.fetchall(
                "SELECT * FROM repositories WHERE status = ? ORDER BY path",
                (status.value,),
            )
        return [_row_to_repo(r) for r in rows]


def _row_to_repo(row: object) -> Repository:
    return Repository(
        id=str(row["id"]),  # type: ignore[index]
        path=Path(str(row["path"])),  # type: ignore[index]
        git_dir=Path(str(row["git_dir"])),  # type: ignore[index]
        fingerprint=str(row["fingerprint"]),  # type: ignore[index]
        status=RepoStatus(str(row["status"])),  # type: ignore[index]
        dirty=bool(int(row["dirty"])),  # type: ignore[index]
        last_seen_at=str(row["last_seen_at"]),  # type: ignore[index]
        created_at=str(row["created_at"]),  # type: ignore[index]
        updated_at=str(row["updated_at"]),  # type: ignore[index]
    )
