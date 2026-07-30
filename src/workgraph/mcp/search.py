# SPDX-License-Identifier: Apache-2.0
"""``workgraph_search`` — exhaustive, deterministic cross-repo pattern scan.

Investigation 031 / Phase 12: in-process walk (not PluginManager, not
``Snippet``/``merge_snippets``). Provenance banner uses ``source=local_scan``
(ADR-0030 amendment). Reuses ``config_refs._SKIP_DIR_NAMES`` bounding.
"""

from __future__ import annotations

import fnmatch
import os
import re
import subprocess
import time
from collections.abc import Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path

from workgraph.db import Database, Migrator
from workgraph.discovery.groups import RepoGroupStore
from workgraph.framework import resolve_data_dir
from workgraph.graph.config_refs import _SKIP_DIR_NAMES
from workgraph.mcp.context import ContextError, _resolve_group
from workgraph.platform import get_platform
from workgraph.watch import load_watch_config

# Investigation 031 optional default: 1 MiB — skip larger files rather than
# loading them into memory for line scans (config_refs has no size gate).
DEFAULT_MAX_FILE_BYTES = 1_048_576
DEFAULT_TIMEOUT_SECONDS = 60.0
DEFAULT_MAX_MATCHES_PER_REPO = 50
_BINARY_PROBE_BYTES = 8_192


@dataclass(frozen=True, slots=True)
class SearchRequest:
    pattern: str
    regex: bool = False
    active_file: str | None = None
    file_glob: str | None = None
    repos: tuple[str, ...] | None = None
    max_matches_per_repo: int = DEFAULT_MAX_MATCHES_PER_REPO
    context_lines: int = 0
    config_path: Path | None = None
    cwd: Path | None = None
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES


@dataclass(slots=True)
class _RepoSearchResult:
    repo: str
    lines: list[str] = field(default_factory=list)
    omitted: int = 0
    timed_out: bool = False
    error: str | None = None


def build_search(request: SearchRequest) -> str:
    """Fan out an exhaustive pattern scan across repo_group members."""
    pattern = request.pattern
    if not pattern:
        raise ContextError("pattern must not be empty")
    if request.max_matches_per_repo < 1:
        raise ContextError("max_matches_per_repo must be >= 1")
    if request.context_lines < 0:
        raise ContextError("context_lines must be >= 0")

    compiled: re.Pattern[str] | None = None
    if request.regex:
        try:
            compiled = re.compile(pattern)
        except re.error as exc:
            raise ContextError(f"invalid regex: {exc}") from exc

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
        results = _fan_out(
            targets,
            pattern=pattern,
            compiled=compiled,
            file_glob=request.file_glob,
            max_matches=request.max_matches_per_repo,
            context_lines=request.context_lines,
            max_file_bytes=request.max_file_bytes,
            per_repo_timeout=per_repo_timeout,
            overall_timeout=request.timeout_seconds,
        )
        return _format_search(
            group_name=group.name,
            request=request,
            results=results,
            members_searched=len(targets),
            per_repo_timeout=per_repo_timeout,
        )
    finally:
        db.close()


def iter_searchable_files(
    repo_path: Path,
    *,
    file_glob: str | None = None,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
) -> list[Path]:
    """Repo-root-bounded file list for search (shared walker foundation).

    Reuses ``config_refs._SKIP_DIR_NAMES``. Search-only extras vs config
    scanners: binary skip, ``max_file_bytes``, optional ``git check-ignore``
    (stdlib/subprocess only — no new third-party dependency).
    """
    root = repo_path.resolve()
    candidates: list[Path] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if any(part in _SKIP_DIR_NAMES for part in path.parts):
            continue
        try:
            path.relative_to(root)
        except ValueError:
            continue
        candidates.append(path)

    ignored = _git_check_ignore(root, candidates)
    out: list[Path] = []
    for path in candidates:
        rel_posix = path.relative_to(root).as_posix()
        if rel_posix in ignored:
            continue
        if file_glob and not (
            fnmatch.fnmatch(rel_posix, file_glob)
            or fnmatch.fnmatch(path.name, file_glob)
        ):
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if size > max_file_bytes:
            continue
        if _looks_binary(path):
            continue
        out.append(path)
    return sorted(out)


def _git_check_ignore(root: Path, paths: Sequence[Path]) -> set[str]:
    """Relative paths that ``git check-ignore`` marks ignored; empty on failure."""
    if not (root / ".git").exists() or not paths:
        return set()
    rels = []
    for path in paths:
        try:
            rels.append(path.relative_to(root).as_posix())
        except ValueError:
            continue
    if not rels:
        return set()
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "check-ignore", "--stdin", "-z"],
            input="\0".join(rels) + "\0",
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return set()
    # 0 = some ignored; 1 = none ignored; other = error → treat as none
    if proc.returncode not in (0, 1):
        return set()
    return {p for p in proc.stdout.split("\0") if p}


def _looks_binary(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            chunk = fh.read(_BINARY_PROBE_BYTES)
    except OSError:
        return True
    return b"\0" in chunk


def _filter_repos(
    member_paths: Sequence[Path], repos: tuple[str, ...] | None
) -> list[Path]:
    if not repos:
        return list(member_paths)
    wanted = set(repos)
    return [p for p in member_paths if p.name in wanted]


def _fan_out(
    targets: Sequence[Path],
    *,
    pattern: str,
    compiled: re.Pattern[str] | None,
    file_glob: str | None,
    max_matches: int,
    context_lines: int,
    max_file_bytes: int,
    per_repo_timeout: float,
    overall_timeout: float,
) -> list[_RepoSearchResult]:
    """Parallel scan with overall wall clock + per-repo soft timeout.

    Threads cannot be forcibly killed; a timed-out future may still run until
    pool shutdown. We stop *waiting* on it and mark ``timed_out``.
    """
    by_name: dict[str, _RepoSearchResult] = {}
    workers = min(8, max(1, len(targets)))
    deadline = time.monotonic() + overall_timeout
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(
                _search_one_repo,
                path,
                pattern=pattern,
                compiled=compiled,
                file_glob=file_glob,
                max_matches=max_matches,
                context_lines=context_lines,
                max_file_bytes=max_file_bytes,
            ): path
            for path in targets
        }
        pending = set(futures)
        started = {fut: time.monotonic() for fut in pending}
        while pending:
            now = time.monotonic()
            remaining_overall = deadline - now
            if remaining_overall <= 0:
                break
            # Soft per-repo: wait at most per_repo_timeout for the next completion,
            # but never past the overall deadline.
            slice_t = min(per_repo_timeout, remaining_overall)
            done, pending = wait(
                pending, timeout=slice_t, return_when=FIRST_COMPLETED
            )
            for fut in done:
                path = futures[fut]
                try:
                    by_name[path.name] = fut.result()
                except Exception as exc:
                    by_name[path.name] = _RepoSearchResult(
                        repo=path.name, error=str(exc)[:500]
                    )
            # Mark futures that have been running longer than per_repo_timeout
            # without completing as soft-timed-out (stop waiting on them).
            still: set[Future[_RepoSearchResult]] = set()
            now = time.monotonic()
            for fut in pending:
                if now - started[fut] >= per_repo_timeout:
                    path = futures[fut]
                    by_name.setdefault(
                        path.name, _RepoSearchResult(repo=path.name, timed_out=True)
                    )
                else:
                    still.add(fut)
            pending = still
        for fut in pending:
            path = futures[fut]
            by_name.setdefault(
                path.name, _RepoSearchResult(repo=path.name, timed_out=True)
            )

    return [
        by_name.get(p.name, _RepoSearchResult(repo=p.name, error="missing result"))
        for p in targets
    ]


def _search_one_repo(
    repo_path: Path,
    *,
    pattern: str,
    compiled: re.Pattern[str] | None,
    file_glob: str | None,
    max_matches: int,
    context_lines: int,
    max_file_bytes: int,
) -> _RepoSearchResult:
    result = _RepoSearchResult(repo=repo_path.name)
    files = iter_searchable_files(
        repo_path, file_glob=file_glob, max_file_bytes=max_file_bytes
    )
    kept = 0
    omitted = 0
    root = repo_path.resolve()
    for path in files:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        lines = text.splitlines()
        rel = path.relative_to(root).as_posix()
        for i, line in enumerate(lines):
            if compiled is not None:
                hit = compiled.search(line) is not None
            else:
                hit = pattern in line
            if not hit:
                continue
            if kept >= max_matches:
                omitted += 1
                continue
            kept += 1
            lineno = i + 1
            if context_lines > 0:
                start = max(0, i - context_lines)
                for j in range(start, i):
                    result.lines.append(f"{rel}:{j + 1}-:{lines[j]}")
            result.lines.append(f"{rel}:{lineno}:{line}")
            if context_lines > 0:
                end = min(len(lines), i + 1 + context_lines)
                for j in range(i + 1, end):
                    result.lines.append(f"{rel}:{j + 1}+:{lines[j]}")
    result.omitted = omitted
    return result


def _format_search(
    *,
    group_name: str,
    request: SearchRequest,
    results: Sequence[_RepoSearchResult],
    members_searched: int,
    per_repo_timeout: float,
) -> str:
    glob_disp = request.file_glob if request.file_glob else "*"
    repos_disp = ",".join(request.repos) if request.repos else "all"
    lines: list[str] = [
        f"workgraph_search group={group_name} pattern={request.pattern!r} "
        f"regex={request.regex} source=local_scan",
        f"file_glob={glob_disp} repos={repos_disp} "
        f"max_matches_per_repo={request.max_matches_per_repo} "
        f"context_lines={request.context_lines}",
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
        if not r.lines and r.omitted == 0:
            continue
        any_section = True
        lines.append(f"### {r.repo}")
        lines.extend(r.lines)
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


def _open_stores(config_path: Path | None) -> tuple[Database, RepoGroupStore]:
    config = load_watch_config(config_path)
    data_dir = resolve_data_dir(config, get_platform())
    env_data = os.environ.get("WORKGRAPH_DATA_DIR")
    if env_data:
        data_dir = Path(env_data).expanduser().resolve()
    db = Database(data_dir / "workgraph.sqlite3")
    Migrator(db).migrate()
    return db, RepoGroupStore(db)
