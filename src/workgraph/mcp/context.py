# SPDX-License-Identifier: Apache-2.0
"""``workgraph_context`` orchestration: group resolve → CLI fan-out → merge."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from workgraph.db import Database, Migrator
from workgraph.discovery.groups import RepoGroup, RepoGroupStore
from workgraph.discovery.store import RepoStore
from workgraph.framework import resolve_data_dir
from workgraph.graph.store import CrossRepoEdgeStore
from workgraph.mcp.freshness import RepoFreshness, probe_freshness
from workgraph.mcp.merge import Snippet, format_merged, lexical_score, merge_snippets
from workgraph.mcp.ranking import (
    apply_edge_boosts,
    hops_from_seed,
    prune_member_paths,
    structural_edge_snippets,
)
from workgraph.platform import get_platform
from workgraph.plugins.process import ProcessRunner, SubprocessRunner
from workgraph.watch import load_watch_config

NO_GROUP_MESSAGE = (
    "No repo_group covers this workspace. Run "
    "`workgraph repos group suggest` then "
    "`workgraph repos group accept <suggestion> --confirm` "
    "(or create/add members explicitly). "
    "Phase 1.5 will not guess a scope."
)


class ContextError(RuntimeError):
    """User-facing orchestration failure (missing group, bad path, …)."""


@dataclass(frozen=True, slots=True)
class ContextRequest:
    query: str
    active_file: str | None = None
    config_path: Path | None = None
    cwd: Path | None = None
    char_budget: int = 24_000
    codegraph_binary: str = "codegraph"
    graphify_binary: str = "graphify"
    timeout_seconds: float = 60.0


def build_context(
    request: ContextRequest,
    *,
    runner: ProcessRunner | None = None,
) -> str:
    """Fan out to member repos and return a merged, freshness-stamped answer.

    Phase 5a (Decision 026): prune fan-out to the seed repo plus 1-hop
    ``cross_repo_edges`` neighbors, inject structural edge snippets, and
    fuse ``lexical + edge_boost`` before merge. Freshness stamps remain
    per repo actually queried.
    """
    query = request.query.strip()
    if not query:
        raise ContextError("query must not be empty")

    db, groups, _repos, edges_store = _open_stores(request.config_path)
    try:
        group, member_paths = _resolve_group(
            groups,
            active_file=request.active_file,
            cwd=request.cwd or Path.cwd(),
        )
        seed_path = _seed_member_path(
            member_paths,
            active_file=request.active_file,
            cwd=request.cwd or Path.cwd(),
        )
        edges = edges_store.list_for_group(group.id)
        query_paths = prune_member_paths(member_paths, seed_path=seed_path, edges=edges)
        hops = hops_from_seed(edges, str(seed_path.resolve()), seed_name=seed_path.name)

        run = runner or SubprocessRunner()
        snippets: list[Snippet] = []
        freshness: list[RepoFreshness] = []
        for path in query_paths:
            name = path.name
            freshness.append(
                probe_freshness(
                    path,
                    repo_name=name,
                    codegraph_binary=request.codegraph_binary,
                )
            )
            snippets.extend(
                _query_codegraph(
                    run,
                    path,
                    query=query,
                    binary=request.codegraph_binary,
                    timeout=request.timeout_seconds,
                )
            )
            snippets.extend(
                _query_graphify(
                    run,
                    path,
                    query=query,
                    binary=request.graphify_binary,
                    timeout=request.timeout_seconds,
                )
            )

        snippets.extend(
            structural_edge_snippets(hops, query=query, seed_name=seed_path.name)
        )
        fused = apply_edge_boosts(
            snippets, query=query, seed_name=seed_path.name, hops=hops
        )
        merged = merge_snippets(
            fused,
            query=query,
            char_budget=request.char_budget,
            rescore=False,
        )
        return format_merged(
            group_name=group.name,
            freshness_lines=[f.as_of_line() for f in freshness],
            snippets=merged,
            query=query,
        )
    finally:
        db.close()


def _open_stores(
    config_path: Path | None,
) -> tuple[Database, RepoGroupStore, RepoStore, CrossRepoEdgeStore]:
    config = load_watch_config(config_path)
    data_dir = resolve_data_dir(config, get_platform())
    # Allow fixture/tests to pin data_dir via env without a TOML file.
    env_data = os.environ.get("WORKGRAPH_DATA_DIR")
    if env_data:
        data_dir = Path(env_data).expanduser().resolve()
    db = Database(data_dir / "workgraph.sqlite3")
    Migrator(db).migrate()
    return (
        db,
        RepoGroupStore(db),
        RepoStore(db),
        CrossRepoEdgeStore(db),
    )


def _seed_member_path(
    member_paths: Sequence[Path],
    *,
    active_file: str | None,
    cwd: Path,
) -> Path:
    """Member repo covering active_file (else cwd); first member as last resort."""
    anchor = Path(active_file).expanduser().resolve() if active_file else cwd.resolve()
    for path in member_paths:
        if _covers(path, anchor):
            return path
    return member_paths[0]


def _resolve_group(
    groups: RepoGroupStore,
    *,
    active_file: str | None,
    cwd: Path,
) -> tuple[RepoGroup, list[Path]]:
    """Map caller location → unique repo_group; never invent a group."""
    anchor = Path(active_file).expanduser().resolve() if active_file else cwd.resolve()
    matches: list[tuple[RepoGroup, list[Path]]] = []
    for group, members in groups.list_groups_with_members():
        paths = [
            p for p in (_member_path(m.repo_key) for m in members) if p is not None
        ]
        if not paths:
            continue
        if any(_covers(p, anchor) for p in paths):
            matches.append((group, paths))
    if not matches:
        # Also accept: active file unset but WORKGRAPH_GROUP names a group.
        named = os.environ.get("WORKGRAPH_GROUP", "").strip()
        if named:
            g = groups.get_by_name(named)
            if g is not None:
                members = groups.list_members(g.name)
                paths = [
                    p
                    for p in (_member_path(m.repo_key) for m in members)
                    if p is not None
                ]
                if paths:
                    return g, paths
        raise ContextError(NO_GROUP_MESSAGE)
    if len(matches) > 1:
        names = ", ".join(sorted({g.name for g, _ in matches}))
        raise ContextError(
            f"Multiple repo_groups cover this path ({names}). "
            "Narrow with active_file inside one member, or set "
            "WORKGRAPH_GROUP=<name>."
        )
    return matches[0]


def _member_path(repo_key: str) -> Path | None:
    path = Path(repo_key).expanduser()
    try:
        return path.resolve()
    except OSError:
        return None


def _covers(repo_path: Path, anchor: Path) -> bool:
    try:
        return anchor == repo_path or anchor.is_relative_to(repo_path)
    except (ValueError, OSError):
        return False


def _query_codegraph(
    runner: ProcessRunner,
    repo_path: Path,
    *,
    query: str,
    binary: str,
    timeout: float,
) -> list[Snippet]:
    out: list[Snippet] = []
    # Prefer structured query JSON.
    q = runner.run(
        [binary, "query", "-p", str(repo_path), "-j", "-l", "8", query],
        timeout=timeout,
    )
    if q.returncode == 0 and q.stdout.strip():
        text = _format_codegraph_query_json(q.stdout)
        if text:
            out.append(
                Snippet(
                    repo=repo_path.name,
                    provider="codegraph",
                    text=text,
                    score=lexical_score(query, text),
                )
            )
    # Explore adds call-path context (text).
    ex = runner.run(
        [binary, "explore", "-p", str(repo_path), "--max-files", "4", query],
        timeout=timeout,
    )
    if ex.returncode == 0 and ex.stdout.strip():
        text = ex.stdout.strip()
        if len(text) > 8_000:
            text = text[:8_000] + "\n…[truncated]"
        out.append(
            Snippet(
                repo=repo_path.name,
                provider="codegraph",
                text=text,
                score=lexical_score(query, text),
            )
        )
    return out


def _query_graphify(
    runner: ProcessRunner,
    repo_path: Path,
    *,
    query: str,
    binary: str,
    timeout: float,
) -> list[Snippet]:
    graph = repo_path / "graphify-out" / "graph.json"
    argv = [binary, "query", query, "--budget", "1200"]
    if graph.is_file():
        argv.extend(["--graph", str(graph.resolve())])
    try:
        proc = runner.run(argv, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [
            Snippet(
                repo=repo_path.name,
                provider="graphify",
                text=f"(graphify query failed: {exc})",
                score=0.0,
            )
        ]
    if proc.returncode != 0 or not proc.stdout.strip():
        err = (proc.stderr or proc.stdout or "empty").strip()
        return [
            Snippet(
                repo=repo_path.name,
                provider="graphify",
                text=f"(graphify query failed: {err[:500]})",
                score=0.0,
            )
        ]
    text = proc.stdout.strip()
    if len(text) > 8_000:
        text = text[:8_000] + "\n…[truncated]"
    return [
        Snippet(
            repo=repo_path.name,
            provider="graphify",
            text=text,
            score=lexical_score(query, text),
        )
    ]


def _format_codegraph_query_json(raw: str) -> str:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return raw.strip()[:4_000]
    if not isinstance(data, list):
        return raw.strip()[:4_000]
    lines: list[str] = []
    for item in data[:8]:
        if not isinstance(item, dict):
            continue
        node = item.get("node") or {}
        score = item.get("score")
        name = node.get("name") or "?"
        kind = node.get("kind") or "?"
        path = node.get("filePath") or node.get("file_path") or "?"
        qn = node.get("qualifiedName") or node.get("qualified_name") or ""
        start = node.get("startLine") or node.get("start_line") or "?"
        lines.append(f"- {kind} {name} @ {path}:{start} score={score} {qn}".strip())
    return "\n".join(lines)


def member_paths_for_group(groups: RepoGroupStore, name: str) -> Sequence[Path]:
    """Test helper: list resolved member paths for a group name."""
    members = groups.list_members(name)
    return [p for p in (_member_path(m.repo_key) for m in members) if p is not None]
