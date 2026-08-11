# SPDX-License-Identifier: Apache-2.0
"""``workgraph_files`` — bounded, deterministic cross-repo file-glob listing.

Investigation 031/032 Phase 12 close-out: the file-listing complement to
``workgraph_search``'s content scan. No file content is read for matching —
only path/glob comparison against ``search.py``'s existing
``iter_searchable_files`` walker (``config_refs._SKIP_DIR_NAMES`` bounding,
binary-probe/size-gate, ``git check-ignore``; reused, not reimplemented).
Provenance banner uses ``source=local_scan`` (ADR-0030 amendment — the same
label ``workgraph_search`` uses, since this is also an in-process,
repo-root-bounded filesystem scan, not a ``Snippet`` channel).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

from workgraph.mcp._fanout import fan_out_repos
from workgraph.mcp.context import ContextError, _resolve_group
from workgraph.mcp.search import (
    DEFAULT_MAX_FILE_BYTES,
    DEFAULT_MAX_MATCHES_PER_REPO,
    DEFAULT_TIMEOUT_SECONDS,
    _filter_repos,
    _open_stores,
    iter_searchable_files,
)


@dataclass(frozen=True, slots=True)
class FilesRequest:
    file_glob: str
    active_file: str | None = None
    repos: tuple[str, ...] | None = None
    max_matches_per_repo: int = DEFAULT_MAX_MATCHES_PER_REPO
    config_path: Path | None = None
    cwd: Path | None = None
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES


@dataclass(slots=True)
class _RepoFilesResult:
    repo: str
    paths: list[str] = field(default_factory=list)
    omitted: int = 0
    timed_out: bool = False
    error: str | None = None


def build_files(request: FilesRequest) -> str:
    """Fan out a bounded glob-only file listing across repo_group members."""
    if not request.file_glob:
        raise ContextError("file_glob must not be empty")
    if request.max_matches_per_repo < 1:
        raise ContextError("max_matches_per_repo must be >= 1")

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

        n = len(targets)
        per_repo_timeout = max(5.0, min(15.0, request.timeout_seconds / max(1, n)))
        results = fan_out_repos(
            targets,
            partial(
                _list_one_repo,
                file_glob=request.file_glob,
                max_matches=request.max_matches_per_repo,
                max_file_bytes=request.max_file_bytes,
            ),
            timed_out_factory=lambda name: _RepoFilesResult(
                repo=name, timed_out=True
            ),
            error_factory=lambda name, msg: _RepoFilesResult(repo=name, error=msg),
            per_repo_timeout=per_repo_timeout,
            overall_timeout=request.timeout_seconds,
        )
        return _format_files(
            group_name=group.name,
            request=request,
            results=results,
            members_searched=len(targets),
            per_repo_timeout=per_repo_timeout,
        )
    finally:
        db.close()


def _list_one_repo(
    repo_path: Path,
    *,
    file_glob: str,
    max_matches: int,
    max_file_bytes: int,
) -> _RepoFilesResult:
    result = _RepoFilesResult(repo=repo_path.name)
    root = repo_path.resolve()
    files = iter_searchable_files(
        repo_path, file_glob=file_glob, max_file_bytes=max_file_bytes
    )
    for path in files:
        if len(result.paths) >= max_matches:
            result.omitted += 1
            continue
        result.paths.append(path.relative_to(root).as_posix())
    return result


def _format_files(
    *,
    group_name: str,
    request: FilesRequest,
    results: Sequence[_RepoFilesResult],
    members_searched: int,
    per_repo_timeout: float,
) -> str:
    repos_disp = ",".join(request.repos) if request.repos else "all"
    lines: list[str] = [
        f"workgraph_files group={group_name} file_glob={request.file_glob!r} "
        "source=local_scan",
        f"repos={repos_disp} max_matches_per_repo={request.max_matches_per_repo}",
        f"# timeout_seconds={request.timeout_seconds} "
        f"per_repo_timeout={per_repo_timeout:.1f} "
        f"members_searched={members_searched}",
        "",
    ]
    any_section = False
    for r in results:
        if r.timed_out:
            lines.append(f"### {r.repo}")
            lines.append(f"# timed_out: {r.repo}")
            lines.append("")
            any_section = True
            continue
        if r.error:
            lines.append(f"### {r.repo}")
            lines.append(f"# error: {r.error}")
            lines.append("")
            any_section = True
            continue
        if not r.paths and r.omitted == 0:
            continue
        any_section = True
        lines.append(f"### {r.repo}")
        lines.extend(r.paths)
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
