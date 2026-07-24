# SPDX-License-Identifier: Apache-2.0
"""Freshness stamps: HEAD vs index commit (ADR-0017 / Phase 1.5)."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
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


def commit_in_repo(repo_path: Path, sha: str) -> bool:
    """True when ``sha`` names a commit object inside ``repo_path``.

    Defends against contaminated ``graphify-out/graph.json`` stamps that
    advertise another repository's SHA (Investigation 009 ``6544e11`` anomaly).

    Object existence only — same-origin worktrees share an object store, so a
    sibling tip can pass this check. Use :func:`commit_ancestor_of_head` when
    the stamp must belong to this worktree's branch history (ADR-0031).
    """
    cleaned = sha.strip()
    if len(cleaned) < 7:
        return False
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_path), "cat-file", "-t", cleaned],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0 and proc.stdout.strip() == "commit"


def commit_ancestor_of_head(repo_path: Path, sha: str) -> bool:
    """True when ``sha`` is an ancestor of ``HEAD`` (inclusive) in ``repo_path``.

    ADR-0031: shared-object-store sibling tips exist as commits but are not in
    this worktree's history — treat those like foreign stamps for freshness
    wording, not as ``graphify index behind HEAD``.
    """
    cleaned = sha.strip()
    if len(cleaned) < 7:
        return False
    try:
        proc = subprocess.run(
            [
                "git",
                "-C",
                str(repo_path),
                "merge-base",
                "--is-ancestor",
                cleaned,
                "HEAD",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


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
    raw_index = graphify_built_at_commit(repo_path)
    cg_dirty = codegraph_pending_dirty(repo_path, binary=codegraph_binary)

    details: list[str] = []
    stale = False
    foreign_stamp = False
    index: str | None = raw_index

    if index is not None and not commit_in_repo(repo_path, index):
        # Data contamination: stamp is not a commit object in *this* object
        # store (Investigation 009 foreign SHA). Do not advertise it.
        details.append("graphify built_at_commit not in this repo")
        stale = True
        foreign_stamp = True
        index = None
    elif (
        index is not None
        and head is not None
        and not commit_ancestor_of_head(repo_path, index)
    ):
        # Shared object store (same-origin worktrees): stamp names a real
        # commit that is not on this worktree's branch history (ADR-0031).
        details.append("graphify built_at_commit not in this worktree's branch history")
        stale = True
        foreign_stamp = True
        index = None
    elif index is None:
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

    # Foreign stamps must not fall back to HEAD as the "as of" value — callers
    # would silently treat HEAD as indexed. Prefer "?" until a valid stamp exists.
    if foreign_stamp:
        index_sha: str | None = None
    else:
        index_sha = index or head

    return RepoFreshness(
        repo_name=name,
        repo_path=repo_path,
        head_sha=head,
        index_sha=index_sha,
        stale=stale,
        detail="; ".join(details),
    )


def edges_snapshot_line(
    *,
    computed_at: str | None,
    member_heads: dict[str, str | None],
    generation: int | None = None,
) -> str:
    """Honest single-snapshot line for ``cross_repo_edges`` (ADR-0025).

    Edges remain one live replace-group snapshot; this surfaces the compute
    timestamp and the member HEAD combination they were queried against.
    ``generation`` (ADR-0032 Surface A/point 4, optional for callers that
    have not yet adopted generation pinning) is the ``repo_groups.generation``
    the caller's reads were pinned to via ``Database.read_transaction()``.
    """
    parts = [
        f"{name}@{(sha or '?')[:7]}"
        for name, sha in sorted(member_heads.items(), key=lambda kv: kv[0])
    ]
    combo = ", ".join(parts) if parts else "(no members)"
    gen_suffix = f", generation {generation}" if generation is not None else ""
    if computed_at is None:
        return f"cross_repo_edges: none computed yet (member HEADs: {combo})"
    return (
        f"cross_repo_edges computed at {computed_at}{gen_suffix} "
        f"(member HEADs: {combo})"
    )


def datasource_hop_freshness_note(hop_count: int) -> str:
    """Honesty caveat for datasource hops considered in ranking (ADR-0032
    Surface B, Investigation 015).

    Unlike ``cross_repo_edges`` (see ``edges_snapshot_line``, generation-
    pinned via ``Database.read_transaction()``), ``datasources`` /
    ``datasource_references`` carry no ``generation`` column at all — there
    is no "generation N" claim to make about them. A datasource-hop read
    still happens inside the same ``read_transaction()`` block as the
    ``cross_repo_edges`` reads, so it reflects one consistent point-in-time
    view of the whole call — but that is a read-isolation guarantee, not a
    publication-generation guarantee, and this line says so explicitly
    rather than let the ``generation N`` line above imply a coverage it
    doesn't have. Always returned (not ``None`` on zero) — ``workgraph_context``
    now unconditionally considers datasource hops, so silence would read as
    "this wasn't checked" when it was.
    """
    return (
        f"datasource_hops considered: {hop_count} (reflects the latest "
        "committed scan, not a generation-pinned snapshot — datasources/"
        "datasource_references carry no generation column, unlike "
        "cross_repo_edges above)"
    )


def same_origin_freshness_line(member_paths: Sequence[Path]) -> str | None:
    """ADR-0029 explainability line when same-origin pairs are in the group."""
    from workgraph.discovery.groups import same_origin_suppression_note

    return same_origin_suppression_note(member_paths)


def stale_impact_warning_lines(
    freshness: RepoFreshness,
    *,
    symbol: str,
) -> list[str]:
    """Unmissable ADR-0030 warn-loud block when seed indexes lag HEAD (H5)."""
    if not freshness.stale:
        return []
    head = (freshness.head_sha or "?")[:7]
    indexed = (freshness.index_sha or "?")[:7]
    return [
        "## STALE WARNING (ADR-0030) — provider index may not match current HEAD",
        (
            f"# Symbol {symbol!r} may not exist at current HEAD; "
            f"last index as of {indexed}; HEAD is {head}; {freshness.detail}"
        ),
        (
            "# Impact / recommendations below are from a lagging provider index "
            "— verify before acting."
        ),
        "",
    ]


def _sha_equal(a: str, b: str) -> bool:
    a = a.strip().lower()
    b = b.strip().lower()
    n = min(len(a), len(b), 40)
    if n < 7:
        return a == b
    return a[:n] == b[:n]
