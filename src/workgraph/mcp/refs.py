# SPDX-License-Identifier: Apache-2.0
"""``workgraph_refs`` — exhaustive same-file/structural token references.

ADR-0035 Option (a): reuses :func:`workgraph.graph.config_refs.find_config_references`
(the same structural scanner already used to compute ``config_reference``
cross-repo edges) rather than building a second scanner or a new cross-file
symbol index. Passing ``member_names=(symbol,)`` reuses that function's
existing same-line / field-aware matching (docker-compose ``services:``,
GitHub Actions workflow ``uses:``, Kubernetes ``containers:``/``image:``,
and the generic per-line token scan elsewhere) for an arbitrary caller-given
token, not just other repo_group member names — the R37/R38 false-positive
carve-outs apply unchanged.

**Hard scope limits** (do not treat this as a general "find references"):

- Whole-token, case-sensitive match only (same ``_TOKEN_SPLIT`` boundary as
  ``find_config_references`` — no substring, no fuzzy, no regex).
- Structured config files only (the same walk ``find_config_references``
  performs) — no source code, no prose docs, no arbitrary file types. For a
  literal-text sweep over all file types, use ``workgraph_search`` instead.
- A repo whose own name equals ``symbol`` never matches inside its own
  files — this reuses ``find_config_references``'s self-exclusion (a repo
  does not get a "reference" edge to its own name), which also means this
  is not IDE-grade "find all references" for a repo's own symbol.
- Not a cross-file call-graph / symbol-table lookup — for that, use
  ``codegraph_explore`` (CodeGraph) or Graphify's provider tools; ADR-0035
  rejected a WorkGraph-owned symbol index as duplicating those providers.

Provenance: ``source=local_scan`` (ADR-0030), matching ``workgraph_search``/
``workgraph_files``'s exhaustive-tool contract — explicit per-repo omitted
cap, never a silent drop.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

from workgraph.checkouts import (
    DEFAULT_ROLE,
    check_role,
    roles_by_path,
    roles_for_members,
)
from workgraph.graph.config_refs import find_config_references
from workgraph.graph.models import ConfigHit
from workgraph.mcp._fanout import fan_out_repos
from workgraph.mcp.context import ContextError, _resolve_group
from workgraph.mcp.search import (
    DEFAULT_MAX_MATCHES_PER_REPO,
    DEFAULT_TIMEOUT_SECONDS,
    _filter_repos,
    _open_stores,
)


@dataclass(frozen=True, slots=True)
class RefsRequest:
    symbol: str
    active_file: str | None = None
    repos: tuple[str, ...] | None = None
    max_matches_per_repo: int = DEFAULT_MAX_MATCHES_PER_REPO
    config_path: Path | None = None
    cwd: Path | None = None
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    # Product plan B5.1: only scan members whose checkout has this role.
    role: str | None = None


@dataclass(slots=True)
class _RepoRefsResult:
    repo: str
    hits: list[ConfigHit] = field(default_factory=list)
    omitted: int = 0
    timed_out: bool = False
    error: str | None = None


def build_refs(request: RefsRequest) -> str:
    """Fan out an exhaustive structural-reference scan across repo_group members."""
    symbol = request.symbol.strip()
    if not symbol:
        raise ContextError("symbol must not be empty")
    if request.max_matches_per_repo < 1:
        raise ContextError("max_matches_per_repo must be >= 1")
    try:
        role_filter = check_role(request.role)
    except ValueError as exc:
        raise ContextError(str(exc)) from exc

    db, groups = _open_stores(request.config_path)
    try:
        group, member_paths = _resolve_group(
            groups,
            active_file=request.active_file,
            cwd=request.cwd or Path.cwd(),
        )
        targets = _filter_repos(member_paths, request.repos)
        if not targets:
            wanted = list(request.repos) if request.repos else []
            raise ContextError(
                f"no matching repos in group {group.name!r} for repos={wanted!r}"
            )
        roles_by_repo = roles_for_members(member_paths, roles_by_path(db))
        if role_filter is not None:
            targets = [p for p in targets if roles_by_repo[p.name] == role_filter]
            if not targets:
                raise ContextError(
                    f"no repos in group {group.name!r} with role={role_filter} "
                    "(unregistered checkouts are role=developer; see "
                    "workgraph_checkouts)"
                )

        n = len(targets)
        per_repo_timeout = max(5.0, min(15.0, request.timeout_seconds / max(1, n)))
        results = fan_out_repos(
            targets,
            partial(
                _refs_one_repo,
                symbol=symbol,
                max_matches=request.max_matches_per_repo,
            ),
            timed_out_factory=lambda name: _RepoRefsResult(repo=name, timed_out=True),
            error_factory=lambda name, msg: _RepoRefsResult(repo=name, error=msg),
            per_repo_timeout=per_repo_timeout,
            overall_timeout=request.timeout_seconds,
        )
        return _format_refs(
            group_name=group.name,
            request=request,
            symbol=symbol,
            results=results,
            members_searched=len(targets),
            per_repo_timeout=per_repo_timeout,
            roles_by_repo=roles_by_repo,
            role_filter=role_filter,
        )
    finally:
        db.close()


def _refs_one_repo(
    repo_path: Path,
    *,
    symbol: str,
    max_matches: int,
) -> _RepoRefsResult:
    result = _RepoRefsResult(repo=repo_path.name)
    all_hits = find_config_references(
        repo_path,
        repo_name=repo_path.name,
        member_names=(symbol,),
    )
    for hit in all_hits:
        if len(result.hits) >= max_matches:
            result.omitted += 1
            continue
        result.hits.append(hit)
    return result


def _format_refs(
    *,
    group_name: str,
    request: RefsRequest,
    symbol: str,
    results: Sequence[_RepoRefsResult],
    members_searched: int,
    per_repo_timeout: float,
    roles_by_repo: dict[str, str] | None = None,
    role_filter: str | None = None,
) -> str:
    roles = roles_by_repo or {}

    def heading(repo: str) -> str:
        return f"### {repo} role={roles.get(repo, DEFAULT_ROLE)}"

    repos_disp = ",".join(request.repos) if request.repos else "all"
    lines: list[str] = [
        f"workgraph_refs group={group_name} symbol={symbol!r} source=local_scan",
        f"repos={repos_disp} max_matches_per_repo={request.max_matches_per_repo}",
        f"# timeout_seconds={request.timeout_seconds} "
        f"per_repo_timeout={per_repo_timeout:.1f} "
        f"members_searched={members_searched}",
    ]
    if role_filter is not None:
        lines.append(f"# role={role_filter}")
    lines.append("")
    any_section = False
    for r in results:
        if r.timed_out:
            lines.append(heading(r.repo))
            lines.append(f"# timed_out: {r.repo}")
            lines.append("")
            any_section = True
            continue
        if r.error:
            lines.append(heading(r.repo))
            lines.append(f"# error: {r.error}")
            lines.append("")
            any_section = True
            continue
        if not r.hits and r.omitted == 0:
            continue
        any_section = True
        lines.append(heading(r.repo))
        for hit in r.hits:
            lines.append(f"{hit.file_path}:{hit.line}:{hit.raw_line}")
        if r.omitted:
            lines.append(
                f"# omitted: {r.omitted} matches "
                f"(hit max_matches_per_repo={request.max_matches_per_repo})"
            )
        lines.append("")
    if not any_section:
        lines.append("(no matches in any searched repo)")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
