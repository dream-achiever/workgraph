# SPDX-License-Identifier: Apache-2.0
"""``workgraph_context`` orchestration: group resolve → CLI fan-out → merge."""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from workgraph.checkouts import (
    DEFAULT_ROLE,
    check_role,
    roles_by_path,
    roles_for_members,
)
from workgraph.db import Database, Migrator
from workgraph.discovery.environments import EnvironmentStore, expected_ref_lines
from workgraph.discovery.groups import RepoGroup, RepoGroupStore, repo_key_for_path
from workgraph.discovery.store import RepoStore
from workgraph.framework import resolve_data_dir
from workgraph.graph.blast_radius import (
    datasource_hops_for_repo,
    datasource_hops_to_edge_hops,
)
from workgraph.graph.config_refs import _SKIP_DIR_NAMES
from workgraph.graph.store import CrossRepoEdgeStore, DatasourceStore
from workgraph.mcp.freshness import (
    RepoFreshness,
    datasource_hop_freshness_note,
    edges_snapshot_line,
    git_head_sha,
    probe_freshness,
    same_origin_freshness_line,
)
from workgraph.mcp.merge import Snippet, format_merged, lexical_score, merge_snippets
from workgraph.mcp.provider_invoke import (
    build_query_manager,
    invoke_codegraph_explore,
    invoke_codegraph_query,
    invoke_graphify_query,
)
from workgraph.mcp.ranking import (
    apply_edge_boosts,
    hops_from_seed,
    prune_member_paths,
    structural_edge_snippets,
)
from workgraph.platform import get_platform
from workgraph.plugins import PluginManager
from workgraph.plugins.process import ProcessRunner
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
    # Product plan B5.1: keep only hits from checkouts with this role
    # (developer | release | deployed); ``None`` keeps every member.
    role: str | None = None


def build_context(
    request: ContextRequest,
    *,
    runner: ProcessRunner | None = None,
) -> str:
    """Fan out to member repos and return a merged, freshness-stamped answer.

    Phase 5a (Decision 026): prune fan-out to the seed repo plus 1-hop
    ``cross_repo_edges`` neighbors, inject structural edge snippets, and
    fuse ``lexical + edge_boost`` before merge. Freshness stamps remain
    per repo actually queried. ADR-0032 Surface B (Investigation 015):
    1-hop neighbors reached only through a shared datasource are widened
    into fan-out prune and ranking the same way, via a ``RankableEdge``
    adapter — never a synthesized ``cross_repo_edges`` row.
    """
    query = request.query.strip()
    if not query:
        raise ContextError("query must not be empty")
    try:
        role_filter = check_role(request.role)
    except ValueError as exc:
        raise ContextError(str(exc)) from exc

    db, groups, _repos, edges_store, datasources, environments = _open_stores(
        request.config_path
    )
    try:
        # ADR-0032 "generation pinning" (mechanism a): pin every DB read in
        # this call — group resolution, the early cross_repo_edges read that
        # feeds pruning + hops, and the late cross_repo_edges read that feeds
        # edges_snapshot_line — to one snapshot. Wrap here (not in
        # mcp/server.py) because build_context opens its own db via
        # _open_stores rather than being handed one like blast_radius /
        # coupled_repos. The multi-repo subprocess fan-out holds this read
        # transaction open far longer than those tools; verified empirically
        # (tests/test_generation_pinning.py) that a concurrent correlate_group
        # COMMIT still finishes in tens of ms under a multi-second held-open
        # WAL read — writers append to the WAL without waiting on readers.
        # (Open readers can defer wal_checkpoint; that is not the same as
        # blocking correlate_group, and is acceptable vs default
        # discovery.rescan_seconds=300.)
        with db.read_transaction():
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
            # ADR-0032 Surface B / Investigation 015: datasource hops widen
            # fan-out prune (independent of the ranking weight below — see
            # prune_member_paths's docstring) and flow into ranking as
            # RankableEdge-adapted EdgeHops, reusing apply_edge_boosts /
            # structural_edge_snippets unchanged. Read inside this same
            # read_transaction() block as the cross_repo_edges reads, so the
            # whole response stays one point-in-time view — but datasources/
            # datasource_references carry no generation column, so that is a
            # read-isolation guarantee, not a generation-pinning one
            # (datasource_hop_freshness_note says so explicitly below).
            member_names_by_key = {repo_key_for_path(p): p.name for p in member_paths}
            datasource_hops = datasource_hops_for_repo(
                datasources,
                environments,
                seed_repo_key=repo_key_for_path(seed_path),
                member_names_by_key=member_names_by_key,
            )
            datasource_neighbor_names = {h.neighbor_name for h in datasource_hops}
            query_paths = prune_member_paths(
                member_paths,
                seed_path=seed_path,
                edges=edges,
                datasource_neighbor_names=datasource_neighbor_names,
            )
            hops = hops_from_seed(
                edges, str(seed_path.resolve()), seed_name=seed_path.name
            ) + datasource_hops_to_edge_hops(datasource_hops, seed_name=seed_path.name)
            # B5.1: every hit carries its checkout's role; the optional filter
            # drops members whose checkout has another role before fan-out.
            roles_by_repo = roles_for_members(member_paths, roles_by_path(db))
            if role_filter is not None:
                query_paths = [
                    p for p in query_paths if roles_by_repo[p.name] == role_filter
                ]

            mgr = build_query_manager(
                runner=runner,
                codegraph_binary=request.codegraph_binary,
                graphify_binary=request.graphify_binary,
                timeout_seconds=request.timeout_seconds,
            )
            # ADR-0030 / Investigation 011 H4: freshness is a trust signal
            # over the full group — probe every member before/independent of
            # fan-out prune.
            freshness: list[RepoFreshness] = [
                probe_freshness(
                    path,
                    repo_name=path.name,
                    codegraph_binary=request.codegraph_binary,
                )
                for path in member_paths
            ]
            snippets: list[Snippet] = []
            for path in query_paths:
                snippets.extend(
                    _snippets_from_codegraph(
                        mgr, path, query=query, timeout=request.timeout_seconds
                    )
                )
                snippets.extend(
                    _snippets_from_graphify(
                        mgr, path, query=query, timeout=request.timeout_seconds
                    )
                )
                snippets.extend(_snippets_from_local_docs(path, query=query))

            snippets.extend(
                structural_edge_snippets(hops, query=query, seed_name=seed_path.name)
            )
            if role_filter is not None:
                snippets = [
                    s
                    for s in snippets
                    if roles_by_repo.get(s.repo, DEFAULT_ROLE) == role_filter
                ]
            fused = apply_edge_boosts(
                snippets, query=query, seed_name=seed_path.name, hops=hops
            )
            merged = merge_snippets(
                fused,
                query=query,
                char_budget=request.char_budget,
                rescore=False,
            )
            # ADR-0025: edges are a single live snapshot — stamp the basis
            # explicitly (compute time + member HEAD combination) alongside
            # per-repo as-of lines. ADR-0032 point 4: generation now included
            # too, from the same pinned read as the edges above.
            member_heads = {p.name: git_head_sha(p) for p in member_paths}
            freshness_lines = [f.as_of_line() for f in freshness]
            freshness_lines.append(
                edges_snapshot_line(
                    computed_at=edges_store.latest_computed_at(group.id),
                    member_heads=member_heads,
                    generation=group.generation,
                )
            )
            so_line = same_origin_freshness_line(member_paths)
            if so_line:
                freshness_lines.append(so_line)
            freshness_lines.append(datasource_hop_freshness_note(len(datasource_hops)))
            freshness_lines.extend(expected_ref_lines(environments, member_paths))
            if role_filter is not None:
                freshness_lines.append(
                    role_filter_line(role_filter, member_paths, roles_by_repo)
                )
            return format_merged(
                group_name=group.name,
                freshness_lines=freshness_lines,
                snippets=merged.snippets,
                query=query,
                omitted_by_repo=merged.omitted_by_repo,
                roles_by_repo=roles_by_repo,
            )
    finally:
        db.close()


def role_filter_line(
    role: str, member_paths: Sequence[Path], roles_by_repo: dict[str, str]
) -> str:
    """Say which members a role filter kept, so an empty answer is explained."""
    kept = sorted(p.name for p in member_paths if roles_by_repo[p.name] == role)
    shown = ", ".join(kept) if kept else "none"
    return (
        f"# role filter: role={role} matches {len(kept)} of {len(member_paths)} "
        f"members ({shown}); unregistered checkouts are role=developer"
    )


def _open_stores(
    config_path: Path | None,
) -> tuple[
    Database,
    RepoGroupStore,
    RepoStore,
    CrossRepoEdgeStore,
    DatasourceStore,
    EnvironmentStore,
]:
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
        DatasourceStore(db),
        EnvironmentStore(db),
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


def _snippets_from_codegraph(
    mgr: PluginManager,
    repo_path: Path,
    *,
    query: str,
    timeout: float,
) -> list[Snippet]:
    """Shared verbs ``query`` + ``explore`` (ADR-0024) — no provider branching."""
    out: list[Snippet] = []
    q = invoke_codegraph_query(mgr, repo_path, query=query, timeout=timeout)
    if q.get("ok") and str(q.get("stdout") or "").strip():
        text = _format_codegraph_query_json(str(q["stdout"]))
        if text:
            out.append(
                Snippet(
                    repo=repo_path.name,
                    provider="codegraph",
                    text=text,
                    score=lexical_score(query, text),
                )
            )
    ex = invoke_codegraph_explore(mgr, repo_path, query=query, timeout=timeout)
    if ex.get("ok") and str(ex.get("stdout") or "").strip():
        text = str(ex["stdout"]).strip()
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


def _snippets_from_graphify(
    mgr: PluginManager,
    repo_path: Path,
    *,
    query: str,
    timeout: float,
) -> list[Snippet]:
    result = invoke_graphify_query(mgr, repo_path, query=query, timeout=timeout)
    if not result.get("ok") or not str(result.get("stdout") or "").strip():
        err = str(result.get("error") or result.get("stderr") or "empty").strip()
        return [
            Snippet(
                repo=repo_path.name,
                provider="graphify",
                text=f"(graphify query failed: {err[:500]})",
                score=0.0,
            )
        ]
    text = str(result["stdout"]).strip()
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


def _snippets_from_local_docs(repo_path: Path, *, query: str) -> list[Snippet]:
    """Whole-file ADR/decision/architecture Markdown (Investigation 030, Phase 11).

    Default globs: ``docs/architecture/adr/**/*.md``, ``docs/decisions/**/*.md``,
    ``docs/architecture/**/*.md`` (the third overlaps the first two — deduped
    by resolved path). Markdown only; walk bounded the same way as
    ``config_refs._iter_config_files`` — skip ``_SKIP_DIR_NAMES``, reject any
    path that resolves outside ``repo_path``.
    """
    root = repo_path.resolve()
    prefixes = (
        root / "docs" / "architecture" / "adr",
        root / "docs" / "decisions",
        root / "docs" / "architecture",
    )
    seen: set[Path] = set()
    paths: list[Path] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if any(p in _SKIP_DIR_NAMES for p in path.parts):
            continue
        if path.suffix != ".md":
            continue
        if not any(prefix in path.parents for prefix in prefixes):
            continue
        try:
            resolved = path.resolve()
        except OSError:
            continue
        try:
            resolved.relative_to(root)
        except ValueError:
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        paths.append(path)

    out: list[Snippet] = []
    for path in sorted(paths):
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if len(text) > 8_000:
            text = text[:8_000] + "\n…[truncated]"
        out.append(
            Snippet(
                repo=repo_path.name,
                provider="docs",
                text=text,
                score=lexical_score(query, text),
            )
        )
    return out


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
