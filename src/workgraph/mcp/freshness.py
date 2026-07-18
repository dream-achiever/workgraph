# SPDX-License-Identifier: Apache-2.0
"""Freshness stamps: HEAD vs index commit (ADR-0017 / Phase 1.5)."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class RepoFreshness:
    """What commit a repo's context reflects, plus staleness."""

    repo_name: str
    repo_path: Path
    head_sha: str | None
    index_sha: str | None
    stale: bool
    detail: str

    def as_of_line(self) -> str:
        short = (self.index_sha or "?")[:7]
        head_short = (self.head_sha or "?")[:7]
        line = f"{self.repo_name} as of {short}"
        if self.stale:
            line += f" (STALE — HEAD is {head_short}; {self.detail})"
        elif self.detail:
            line += f" ({self.detail})"
        return line


def git_head_sha(repo_path: Path) -> str | None:
    """Return full HEAD sha, or None if not a git repo / git missing."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_path), "rev-parse", "HEAD"],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    sha = proc.stdout.strip()
    return sha or None


def graphify_built_at_commit(repo_path: Path) -> str | None:
    """Read ``built_at_commit`` from ``graphify-out/graph.json`` if present."""
    path = repo_path / "graphify-out" / "graph.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    raw = data.get("built_at_commit")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return None


def codegraph_pending_dirty(
    repo_path: Path, *, binary: str = "codegraph"
) -> str | None:
    """Return a short dirty reason from ``codegraph status -j``, or None if clean.

    CodeGraph status does not always expose an index commit SHA; pending
    worktree changes are the best staleness signal available via CLI.
    """
    try:
        proc = subprocess.run(
            [binary, "status", "-j", str(repo_path)],
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "codegraph status unavailable"
    if proc.returncode != 0:
        return "codegraph status failed"
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return "codegraph status not JSON"
    pending = data.get("pendingChanges") or {}
    added = int(pending.get("added") or 0)
    modified = int(pending.get("modified") or 0)
    removed = int(pending.get("removed") or 0)
    if added or modified or removed:
        return f"codegraph pendingChanges +{added}/~{modified}/-{removed}"
    mismatch = data.get("worktreeMismatch")
    if mismatch:
        return f"codegraph worktreeMismatch={mismatch}"
    return None


def probe_freshness(
    repo_path: Path,
    *,
    repo_name: str | None = None,
    codegraph_binary: str = "codegraph",
) -> RepoFreshness:
    """Combine HEAD, Graphify ``built_at_commit``, and CodeGraph dirty signals."""
    name = repo_name or repo_path.name
    head = git_head_sha(repo_path)
    index = graphify_built_at_commit(repo_path)
    cg_dirty = codegraph_pending_dirty(repo_path, binary=codegraph_binary)

    details: list[str] = []
    stale = False
    if index is None:
        details.append("no graphify built_at_commit")
        stale = True
    elif head is not None and not _sha_equal(head, index):
        details.append("graphify index behind HEAD")
        stale = True
    if cg_dirty:
        details.append(cg_dirty)
        stale = True
    if not details and head is not None and index is not None:
        details.append("indexes match HEAD")

    return RepoFreshness(
        repo_name=name,
        repo_path=repo_path,
        head_sha=head,
        index_sha=index or head,
        stale=stale,
        detail="; ".join(details),
    )


def _sha_equal(a: str, b: str) -> bool:
    a = a.strip().lower()
    b = b.strip().lower()
    n = min(len(a), len(b), 40)
    if n < 7:
        return a == b
    return a[:n] == b[:n]
