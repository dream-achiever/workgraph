# SPDX-License-Identifier: Apache-2.0
"""Environments: cross-repo branch pairing (ADR-0032 Surface B, Phase 8B).

Mirrors ``discovery/groups.py``'s repo-group pattern exactly: a suggestion
heuristic that never writes, and an explicit ``add --confirm`` (this
module's counterpart of ``accept_suggestion``) that does. Where
``same_origin_worktrees`` (ADR-0029) clusters *same*-origin siblings to
suppress noise edges between them, this clusters *different*-origin
siblings whose current branches share a naming-convention suffix (e.g.
``-DE``, ``-MTV``) to declare a real pairing.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from workgraph.db import Database, utcnow_iso
from workgraph.discovery.groups import (
    origin_identity,
    read_origin_url,
    repo_key_for_path,
)
from workgraph.discovery.models import Repository, read_current_branch

_SUFFIX_RE = re.compile(r"[-_]([A-Za-z][A-Za-z0-9]{0,7})$")


@dataclass(frozen=True, slots=True)
class Environment:
    """Persisted named cross-repo branch pairing."""

    id: str
    name: str
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class EnvironmentMember:
    """Membership row: ``repo_key`` pinned to a declared ``expected_branch``."""

    environment_id: str
    repo_key: str
    expected_branch: str
    added_at: str


@dataclass(frozen=True, slots=True)
class EnvironmentSuggestion:
    """A proposed environment that has not been written to the database."""

    label: str
    reason: str
    repo_keys: tuple[str, ...]
    member_paths: tuple[Path, ...]
    branches: tuple[str, ...]
    kind: str = "branch_suffix"

    @property
    def suggestion_id(self) -> str:
        """Stable id for CLI accept (kind + label)."""
        return f"{self.kind}:{self.label}"


class EnvironmentStore:
    """CRUD for ``environments`` / ``environment_members``."""

    def __init__(self, database: Database) -> None:
        self._db = database

    def create(self, name: str) -> Environment:
        """Create an empty environment. Raises ``ValueError`` if name exists."""
        cleaned = name.strip()
        if not cleaned:
            raise ValueError("environment name must not be empty")
        if self.get_by_name(cleaned) is not None:
            raise ValueError(f"environment already exists: {cleaned}")
        now = utcnow_iso()
        env_id = str(uuid4())
        self._db.execute(
            """
            INSERT INTO environments (id, name, created_at, updated_at)
            VALUES (?, ?, ?, ?)
            """,
            (env_id, cleaned, now, now),
        )
        return self.get(env_id)

    def get(self, environment_id: str) -> Environment:
        rows = self._db.fetchall(
            "SELECT * FROM environments WHERE id = ?", (environment_id,)
        )
        if not rows:
            raise KeyError(environment_id)
        return _row_to_environment(rows[0])

    def get_by_name(self, name: str) -> Environment | None:
        rows = self._db.fetchall(
            "SELECT * FROM environments WHERE name = ?", (name.strip(),)
        )
        if not rows:
            return None
        return _row_to_environment(rows[0])

    def add_member(
        self, environment_name: str, repo_key: str, expected_branch: str
    ) -> EnvironmentMember:
        """Add ``repo_key`` to the named environment (idempotent)."""
        env = self.get_by_name(environment_name)
        if env is None:
            raise KeyError(environment_name)
        key = repo_key.strip()
        if not key:
            raise ValueError("repo_key must not be empty")
        branch = expected_branch.strip()
        if not branch:
            raise ValueError("expected_branch must not be empty")
        now = utcnow_iso()
        self._db.execute(
            """
            INSERT OR IGNORE INTO environment_members
                (environment_id, repo_key, expected_branch, added_at)
            VALUES (?, ?, ?, ?)
            """,
            (env.id, key, branch, now),
        )
        self._db.execute(
            "UPDATE environments SET updated_at = ? WHERE id = ?",
            (now, env.id),
        )
        rows = self._db.fetchall(
            """
            SELECT * FROM environment_members
            WHERE environment_id = ? AND repo_key = ?
            """,
            (env.id, key),
        )
        return _row_to_member(rows[0])

    def list_environments(self) -> list[Environment]:
        rows = self._db.fetchall("SELECT * FROM environments ORDER BY name")
        return [_row_to_environment(r) for r in rows]

    def list_members(self, environment_name: str) -> list[EnvironmentMember]:
        env = self.get_by_name(environment_name)
        if env is None:
            raise KeyError(environment_name)
        rows = self._db.fetchall(
            """
            SELECT * FROM environment_members
            WHERE environment_id = ?
            ORDER BY repo_key
            """,
            (env.id,),
        )
        return [_row_to_member(r) for r in rows]

    def list_environments_with_members(
        self,
    ) -> list[tuple[Environment, list[EnvironmentMember]]]:
        return [(e, self.list_members(e.name)) for e in self.list_environments()]

    def environment_ids_for_repo(self, repo_key: str) -> set[str]:
        """All environment ids ``repo_key`` is a member of (usually 0 or 1)."""
        rows = self._db.fetchall(
            "SELECT environment_id FROM environment_members WHERE repo_key = ?",
            (repo_key,),
        )
        return {str(r["environment_id"]) for r in rows}


def branch_suffix(branch: str) -> str | None:
    """Naming-convention suffix (e.g. ``MTV`` from ``Binder-MTV``), or ``None``."""
    m = _SUFFIX_RE.search(branch)
    if m is None:
        return None
    return m.group(1).upper()


def suggest_environments(
    repos: Sequence[Repository],
    *,
    remote_urls: Mapping[Path, str] | None = None,
) -> list[EnvironmentSuggestion]:
    """Propose environments from different-origin repos on same-suffixed branches.

    Mirror image of ``same_origin_worktrees`` (ADR-0029): that suggestion
    clusters *same*-origin siblings to suppress edges between them; this one
    clusters *different*-origin siblings to declare a real pairing. Because
    membership here is keyed by origin identity (at most one repo per origin
    per suffix), a same-origin pair can never collide into one suggestion.

    Never writes to the database. Callers must ``add`` with ``confirm=True``.
    """
    urls = remote_urls if remote_urls is not None else {}

    def _url_for(repo: Repository) -> str | None:
        url = urls.get(repo.path) or urls.get(repo.path.resolve())
        if url is not None:
            return url
        return read_origin_url(repo.path)

    # suffix -> origin_identity -> (repo, branch); dict-per-origin keeps at
    # most one member per origin per suffix without extra dedup logic.
    by_suffix: dict[str, dict[str, tuple[Repository, str]]] = defaultdict(dict)
    for repo in repos:
        branch = read_current_branch(repo.path)
        if branch is None:
            continue
        suffix = branch_suffix(branch)
        if suffix is None:
            continue
        origin = origin_identity(repo.path, remote_url=_url_for(repo))
        origin_key = origin if origin is not None else f"path:{repo.path.resolve()}"
        by_suffix[suffix].setdefault(origin_key, (repo, branch))

    suggestions: list[EnvironmentSuggestion] = []
    for suffix in sorted(by_suffix):
        entries = by_suffix[suffix]
        if len(entries) < 2:
            continue
        members = sorted(entries.values(), key=lambda rb: str(rb[0].path))
        suggestions.append(
            EnvironmentSuggestion(
                label=suffix,
                reason=(
                    "different-origin repos on branches suffixed "
                    f"-{suffix} (mirror of ADR-0029 same_origin_worktrees)"
                ),
                repo_keys=tuple(repo_key_for_path(r.path) for r, _ in members),
                member_paths=tuple(r.path for r, _ in members),
                branches=tuple(b for _, b in members),
            )
        )
    return suggestions


def accept_environment_suggestion(
    store: EnvironmentStore,
    suggestion: EnvironmentSuggestion,
    *,
    confirm: bool,
) -> Environment:
    """Write a suggestion as an environment. Requires ``confirm=True``; never silent."""
    if not confirm:
        raise ValueError(
            "refusing to create environment from suggestion without confirm=True"
        )
    existing = store.get_by_name(suggestion.label)
    if existing is not None:
        raise ValueError(f"environment already exists: {suggestion.label}")
    env = store.create(suggestion.label)
    for key, branch in zip(suggestion.repo_keys, suggestion.branches, strict=True):
        store.add_member(env.name, key, branch)
    return env


def find_environment_suggestion(
    suggestions: Iterable[EnvironmentSuggestion], suggestion_id: str
) -> EnvironmentSuggestion | None:
    for s in suggestions:
        if s.suggestion_id == suggestion_id or s.label == suggestion_id:
            return s
    return None


def _row_to_environment(row: object) -> Environment:
    return Environment(
        id=str(row["id"]),  # type: ignore[index]
        name=str(row["name"]),  # type: ignore[index]
        created_at=str(row["created_at"]),  # type: ignore[index]
        updated_at=str(row["updated_at"]),  # type: ignore[index]
    )


def _row_to_member(row: object) -> EnvironmentMember:
    return EnvironmentMember(
        environment_id=str(row["environment_id"]),  # type: ignore[index]
        repo_key=str(row["repo_key"]),  # type: ignore[index]
        expected_branch=str(row["expected_branch"]),  # type: ignore[index]
        added_at=str(row["added_at"]),  # type: ignore[index]
    )
