# SPDX-License-Identifier: Apache-2.0
"""Repo groups: persistence and suggestion (Phase 1 — never auto-create)."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from workgraph.db import Database, utcnow_iso
from workgraph.discovery.models import Repository, resolve_git_dir

_SSH_SCP = re.compile(r"^(?:(?P<user>[^@]+)@)?(?P<host>[^:]+):(?P<path>.+)$")
_URL = re.compile(
    r"^(?:(?P<scheme>[a-zA-Z][a-zA-Z0-9+.-]*)://)"
    r"(?:[^/@]+@)?(?P<host>[^/]+)/(?P<path>.+)$"
)


@dataclass(frozen=True, slots=True)
class RepoGroup:
    """Persisted named group of repositories."""

    id: str
    name: str
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class RepoGroupMember:
    """Membership row: ``repo_key`` is a stable path or fingerprint key."""

    group_id: str
    repo_key: str
    added_at: str


@dataclass(frozen=True, slots=True)
class GroupSuggestion:
    """A proposed group that has not been written to the database."""

    kind: str
    label: str
    reason: str
    repo_keys: tuple[str, ...]
    member_paths: tuple[Path, ...]

    @property
    def suggestion_id(self) -> str:
        """Stable id for CLI accept (kind + label)."""
        return f"{self.kind}:{self.label}"


class RepoGroupStore:
    """CRUD for ``repo_groups`` / ``repo_group_members``."""

    def __init__(self, database: Database) -> None:
        self._db = database

    def create(self, name: str) -> RepoGroup:
        """Create an empty group. Raises ``ValueError`` if name exists."""
        cleaned = name.strip()
        if not cleaned:
            raise ValueError("group name must not be empty")
        if self.get_by_name(cleaned) is not None:
            raise ValueError(f"group already exists: {cleaned}")
        now = utcnow_iso()
        group_id = str(uuid4())
        self._db.execute(
            """
            INSERT INTO repo_groups (id, name, created_at, updated_at)
            VALUES (?, ?, ?, ?)
            """,
            (group_id, cleaned, now, now),
        )
        return self.get(group_id)

    def get(self, group_id: str) -> RepoGroup:
        rows = self._db.fetchall(
            "SELECT * FROM repo_groups WHERE id = ?", (group_id,)
        )
        if not rows:
            raise KeyError(group_id)
        return _row_to_group(rows[0])

    def get_by_name(self, name: str) -> RepoGroup | None:
        rows = self._db.fetchall(
            "SELECT * FROM repo_groups WHERE name = ?", (name.strip(),)
        )
        if not rows:
            return None
        return _row_to_group(rows[0])

    def add_member(self, group_name: str, repo_key: str) -> RepoGroupMember:
        """Add ``repo_key`` to the named group (idempotent)."""
        group = self.get_by_name(group_name)
        if group is None:
            raise KeyError(group_name)
        key = repo_key.strip()
        if not key:
            raise ValueError("repo_key must not be empty")
        now = utcnow_iso()
        self._db.execute(
            """
            INSERT OR IGNORE INTO repo_group_members (group_id, repo_key, added_at)
            VALUES (?, ?, ?)
            """,
            (group.id, key, now),
        )
        self._db.execute(
            "UPDATE repo_groups SET updated_at = ? WHERE id = ?",
            (now, group.id),
        )
        rows = self._db.fetchall(
            """
            SELECT * FROM repo_group_members
            WHERE group_id = ? AND repo_key = ?
            """,
            (group.id, key),
        )
        return _row_to_member(rows[0])

    def list_groups(self) -> list[RepoGroup]:
        rows = self._db.fetchall("SELECT * FROM repo_groups ORDER BY name")
        return [_row_to_group(r) for r in rows]

    def list_members(self, group_name: str) -> list[RepoGroupMember]:
        group = self.get_by_name(group_name)
        if group is None:
            raise KeyError(group_name)
        rows = self._db.fetchall(
            """
            SELECT * FROM repo_group_members
            WHERE group_id = ?
            ORDER BY repo_key
            """,
            (group.id,),
        )
        return [_row_to_member(r) for r in rows]

    def list_groups_with_members(
        self,
    ) -> list[tuple[RepoGroup, list[RepoGroupMember]]]:
        return [(g, self.list_members(g.name)) for g in self.list_groups()]


def repo_key_for_path(path: Path) -> str:
    """Canonical membership key: resolved absolute path."""
    return str(path.expanduser().resolve())


def suggest_groups(
    repos: Sequence[Repository],
    *,
    remote_urls: Mapping[Path, str] | None = None,
) -> list[GroupSuggestion]:
    """Propose groups from shared parent dirs or git remote namespaces.

    Never writes to the database. Callers must create/add (or ``accept`` with
    ``--confirm``) explicitly.
    """
    suggestions: list[GroupSuggestion] = []

    by_parent: dict[Path, list[Repository]] = defaultdict(list)
    for repo in repos:
        by_parent[repo.path.parent.resolve()].append(repo)
    for parent, members in sorted(by_parent.items(), key=lambda x: str(x[0])):
        if len(members) < 2:
            continue
        label = parent.name or str(parent)
        suggestions.append(
            GroupSuggestion(
                kind="parent_dir",
                label=label,
                reason=f"repos share parent directory {parent}",
                repo_keys=tuple(repo_key_for_path(m.path) for m in members),
                member_paths=tuple(m.path for m in members),
            )
        )

    urls = remote_urls if remote_urls is not None else {}
    by_ns: dict[str, list[Repository]] = defaultdict(list)
    for repo in repos:
        url = urls.get(repo.path) or urls.get(repo.path.resolve())
        if url is None:
            url = read_origin_url(repo.path)
        if not url:
            continue
        ns = remote_namespace(url)
        if ns is None:
            continue
        by_ns[ns].append(repo)
    for ns, members in sorted(by_ns.items()):
        if len(members) < 2:
            continue
        label = ns.rsplit("/", 1)[-1]
        suggestions.append(
            GroupSuggestion(
                kind="remote_namespace",
                label=label,
                reason=f"repos share git remote namespace {ns}",
                repo_keys=tuple(repo_key_for_path(m.path) for m in members),
                member_paths=tuple(m.path for m in members),
            )
        )

    return suggestions


def accept_suggestion(
    store: RepoGroupStore,
    suggestion: GroupSuggestion,
    *,
    confirm: bool,
) -> RepoGroup:
    """Write a suggestion as a group. Requires ``confirm=True``; never silent."""
    if not confirm:
        raise ValueError(
            "refusing to create group from suggestion without confirm=True"
        )
    existing = store.get_by_name(suggestion.label)
    if existing is not None:
        raise ValueError(f"group already exists: {suggestion.label}")
    group = store.create(suggestion.label)
    for key in suggestion.repo_keys:
        store.add_member(group.name, key)
    return group


def find_suggestion(
    suggestions: Iterable[GroupSuggestion], suggestion_id: str
) -> GroupSuggestion | None:
    for s in suggestions:
        if s.suggestion_id == suggestion_id or s.label == suggestion_id:
            return s
    return None


def read_origin_url(repo_path: Path) -> str | None:
    """Read ``remote.origin.url`` from ``.git/config`` (no git binary)."""
    git_dir = resolve_git_dir(repo_path)
    if git_dir is None:
        return None
    config_path = git_dir / "config"
    if not config_path.is_file():
        return None
    try:
        text = config_path.read_text(encoding="utf-8")
    except OSError:
        return None
    return _parse_origin_url(text)


def remote_namespace(url: str) -> str | None:
    """Return ``host/org`` (or host/first-path-segment) for a clone URL."""
    cleaned = url.strip().removesuffix(".git")
    host: str | None = None
    path: str | None = None
    m = _URL.match(cleaned)
    if m is not None:
        host = m.group("host")
        path = m.group("path")
    else:
        m2 = _SSH_SCP.match(cleaned)
        if m2 is not None:
            host = m2.group("host")
            path = m2.group("path")
    if not host or not path:
        return None
    host = host.split(":", 1)[0]  # strip optional :port from URL host
    parts = [p for p in path.split("/") if p]
    if not parts:
        return None
    org = parts[0]
    return f"{host}/{org}"


def _parse_origin_url(config_text: str) -> str | None:
    in_origin = False
    for raw in config_text.splitlines():
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            in_origin = line.lower() in (
                '[remote "origin"]',
                "[remote 'origin']",
            )
            continue
        if in_origin and line.lower().startswith("url"):
            _, _, value = line.partition("=")
            return value.strip() or None
    return None


def _row_to_group(row: object) -> RepoGroup:
    return RepoGroup(
        id=str(row["id"]),  # type: ignore[index]
        name=str(row["name"]),  # type: ignore[index]
        created_at=str(row["created_at"]),  # type: ignore[index]
        updated_at=str(row["updated_at"]),  # type: ignore[index]
    )


def _row_to_member(row: object) -> RepoGroupMember:
    return RepoGroupMember(
        group_id=str(row["group_id"]),  # type: ignore[index]
        repo_key=str(row["repo_key"]),  # type: ignore[index]
        added_at=str(row["added_at"]),  # type: ignore[index]
    )
