# SPDX-License-Identifier: Apache-2.0
"""``graph.correlate`` job handler and synchronous correlate helper."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from workgraph.db import Job
from workgraph.discovery.groups import RepoGroupStore, repo_key_for_path
from workgraph.graph.change_coupling import (
    DEFAULT_LOOKBACK,
    change_coupling_edges,
    parse_window,
)
from workgraph.graph.config_refs import (
    find_config_references,
    find_datasource_references,
)
from workgraph.graph.contracts import (
    collect_call_sites,
    collect_provider_routes,
    match_contracts,
)
from workgraph.graph.manifests import parse_repo_dependencies, shared_dependency_pairs
from workgraph.graph.models import (
    EDGE_TYPE_CHANGE_COUPLING,
    EDGE_TYPE_CONFIG_REFERENCE,
    EDGE_TYPE_CONTRACT_MATCH,
    EDGE_TYPE_SHARED_DEPENDENCY,
    JOB_KIND_GRAPH_CORRELATE,
    DeclaredDependency,
    correlate_coalesce_key,
)
from workgraph.graph.store import CrossRepoEdgeStore, DatasourceStore
from workgraph.log import get_logger

logger = get_logger(__name__)


class _HandlerRegistry(Protocol):
    def register(self, kind: str, handler: Callable[[Job], None]) -> None:
        """Register a job handler."""


@dataclass
class CorrelateHandler:
    """Correlate manifests + config refs for a repo group.

    Isolates per-repo parse failures: one bad manifest/config tree does not
    abort the rest of the group. Writes replace all edges for the group.
    """

    groups: RepoGroupStore
    edges: CrossRepoEdgeStore
    datasources: DatasourceStore | None = None

    def __call__(self, job: Job) -> None:
        if job.kind != JOB_KIND_GRAPH_CORRELATE:
            raise RuntimeError(f"CorrelateHandler cannot handle kind {job.kind!r}")
        group_id = self._group_id(job)
        group = self.groups.get(group_id)
        result = correlate_group(
            self.groups, self.edges, group.name, datasources=self.datasources
        )
        if result.get("errors"):
            logger.warning(
                "graph.correlate group=%s completed with errors=%s",
                group.name,
                result["errors"],
            )

    def _group_id(self, job: Job) -> str:
        try:
            payload = json.loads(job.payload)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"invalid graph.correlate payload: {exc}") from exc
        if not isinstance(payload, dict):
            raise RuntimeError("graph.correlate payload must be a JSON object")
        group_id = payload.get("group_id")
        if isinstance(group_id, str) and group_id:
            return group_id
        name = payload.get("group_name")
        if isinstance(name, str) and name:
            group = self.groups.get_by_name(name)
            if group is None:
                raise RuntimeError(f"unknown group: {name}")
            return group.id
        raise RuntimeError("graph.correlate payload requires group_id or group_name")


def correlate_group(
    groups: RepoGroupStore,
    edges: CrossRepoEdgeStore,
    group_name: str,
    *,
    codegraph_client: object = None,
    coupling_window: object = None,
    allow_same_origin_edges: bool = False,
    datasources: DatasourceStore | None = None,
) -> dict[str, object]:
    """Synchronously recompute edges for ``group_name``; return summary.

    ``codegraph_client`` may be a ``CodeGraphRouteClient``, ``None``
    (auto-resolve), or ``False`` (skip contract call-site discovery).

    ``coupling_window`` may be a ``timedelta``, a string like ``180d``, or
    ``None`` (Decision 025 default lookback).

    Same-origin member pairs (sibling worktrees / duplicate clones) do not
    emit edges by default (ADR-0029). Pass ``allow_same_origin_edges=True``
    to opt in.

    ``datasources`` (ADR-0032 Surface B), when provided, is also scanned and
    persisted per member alongside the existing config_reference walk. Not
    same-origin-suppressed like ``cross_repo_edges`` — a same-origin sibling
    genuinely referencing the same datastore is still real information, not
    the self-name-token false positive ADR-0029 fixed.
    """
    from datetime import timedelta

    from workgraph.discovery.groups import (
        same_origin_name_pairs,
        same_origin_suppression_note,
    )
    from workgraph.graph.codegraph_routes import (
        CallSiteRoute,
        CodeGraphRouteClient,
        try_create_client,
    )

    group = groups.get_by_name(group_name)
    if group is None:
        raise KeyError(group_name)
    members = groups.list_members(group.name)
    member_paths: dict[str, Path] = {}
    member_keys: dict[str, str] = {}
    errors: list[str] = []

    try:
        if coupling_window is None:
            lookback = DEFAULT_LOOKBACK
        elif isinstance(coupling_window, (str, timedelta)):
            lookback = parse_window(coupling_window)
        else:
            errors.append("invalid coupling_window; using default 180d")
            lookback = DEFAULT_LOOKBACK
    except ValueError as exc:
        errors.append(f"coupling window: {exc}")
        lookback = DEFAULT_LOOKBACK

    for m in members:
        path = Path(m.repo_key)
        try:
            resolved = path.expanduser().resolve()
        except OSError as exc:
            errors.append(f"{m.repo_key}: resolve failed: {exc}")
            continue
        if not resolved.is_dir():
            errors.append(f"{m.repo_key}: not a directory")
            continue
        name = resolved.name
        member_paths[name] = resolved
        member_keys[name] = repo_key_for_path(resolved)

    names = sorted(member_paths)
    same_origin_pairs = same_origin_name_pairs(member_paths)
    skip_pairs = (
        {frozenset(p) for p in same_origin_pairs}
        if not allow_same_origin_edges
        else set()
    )
    deps_by_repo: dict[str, list[DeclaredDependency]] = {}
    for name in names:
        try:
            deps_by_repo[name] = parse_repo_dependencies(member_paths[name])
        except Exception as exc:
            errors.append(f"{name}: manifest parse failed: {type(exc).__name__}: {exc}")
            deps_by_repo[name] = []
            logger.exception("manifest parse failed repo=%s", name)

    edge_rows: list[
        tuple[str, str, str, str, str, float, dict[str, object]]
    ] = []

    for a, b, dep_a, dep_b in shared_dependency_pairs(deps_by_repo):
        if frozenset({a, b}) in skip_pairs:
            continue
        edge_rows.append(
            (
                EDGE_TYPE_SHARED_DEPENDENCY,
                member_keys[a],
                f"{dep_a.coordinate}@{dep_a.version}",
                member_keys[b],
                f"{dep_b.coordinate}@{dep_b.version}",
                1.0,
                {
                    "coordinate": dep_a.coordinate,
                    "src_version": dep_a.version,
                    "dst_version": dep_b.version,
                    "src_manifest": dep_a.manifest_path,
                    "dst_manifest": dep_b.manifest_path,
                    "src_kind": dep_a.kind,
                    "dst_kind": dep_b.kind,
                    "src_repo": a,
                    "dst_repo": b,
                },
            )
        )

    for name in names:
        try:
            hits = find_config_references(
                member_paths[name],
                repo_name=name,
                member_names=names,
            )
        except Exception as exc:
            errors.append(f"{name}: config parse failed: {type(exc).__name__}: {exc}")
            logger.exception("config parse failed repo=%s", name)
            continue
        for hit in hits:
            if hit.dst_repo_name not in member_keys:
                continue
            if frozenset({hit.src_repo_name, hit.dst_repo_name}) in skip_pairs:
                continue
            edge_rows.append(
                (
                    EDGE_TYPE_CONFIG_REFERENCE,
                    member_keys[hit.src_repo_name],
                    f"{hit.file_path}:{hit.line}:{hit.key}",
                    member_keys[hit.dst_repo_name],
                    hit.dst_repo_name,
                    1.0,
                    {
                        "file": hit.file_path,
                        "line": hit.line,
                        "key": hit.key,
                        "line_text": hit.raw_line,
                        "src_repo": hit.src_repo_name,
                        "dst_repo": hit.dst_repo_name,
                    },
                )
            )

    if datasources is not None:
        for name in names:
            try:
                ds_hits = find_datasource_references(member_paths[name], repo_name=name)
            except Exception as exc:
                errors.append(
                    f"{name}: datasource parse failed: {type(exc).__name__}: {exc}"
                )
                logger.exception("datasource parse failed repo=%s", name)
                continue
            datasources.replace_repo_references(member_keys[name], ds_hits)

    client: CodeGraphRouteClient | None
    skip_sites = False
    if codegraph_client is False:
        client = None
        skip_sites = True
    elif isinstance(codegraph_client, CodeGraphRouteClient):
        client = codegraph_client
    elif codegraph_client is None:
        client = try_create_client()
    else:
        client = None
        errors.append("invalid codegraph_client; skipped contract_match")
        skip_sites = True

    providers, openapi_errors = collect_provider_routes(member_paths, client)
    errors.extend(openapi_errors)
    if skip_sites:
        call_sites: dict[str, list[CallSiteRoute]] = {n: [] for n in member_paths}
    else:
        call_sites, site_errors = collect_call_sites(member_paths, client)
        errors.extend(site_errors)
    for row in match_contracts(
        call_sites=call_sites,
        providers=providers,
        member_keys=member_keys,
    ):
        src_name = str(row[6].get("src_repo", ""))
        dst_name = str(row[6].get("dst_repo", ""))
        if frozenset({src_name, dst_name}) in skip_pairs:
            continue
        edge_rows.append(row)

    coupling_rows, coupling_errors = change_coupling_edges(
        member_paths,
        member_keys,
        lookback=lookback,
    )
    errors.extend(coupling_errors)
    for row in coupling_rows:
        src_name = str(row[6].get("src_repo", ""))
        dst_name = str(row[6].get("dst_repo", ""))
        if frozenset({src_name, dst_name}) in skip_pairs:
            continue
        edge_rows.append(row)

    written = edges.replace_group_edges(group.id, edge_rows)
    note = (
        same_origin_suppression_note(member_paths)
        if skip_pairs
        else None
    )
    return {
        "group": group.name,
        "group_id": group.id,
        "members": names,
        "edge_count": len(written),
        "shared_dependency": sum(
            1 for e in written if e.edge_type == EDGE_TYPE_SHARED_DEPENDENCY
        ),
        "config_reference": sum(
            1 for e in written if e.edge_type == EDGE_TYPE_CONFIG_REFERENCE
        ),
        "contract_match": sum(
            1 for e in written if e.edge_type == EDGE_TYPE_CONTRACT_MATCH
        ),
        "change_coupling": sum(
            1 for e in written if e.edge_type == EDGE_TYPE_CHANGE_COUPLING
        ),
        "coupling_lookback_days": max(1, int(lookback.total_seconds() // 86400)),
        "same_origin_pairs_suppressed": [
            f"{a}↔{b}" for a, b in same_origin_pairs
        ]
        if skip_pairs
        else [],
        "same_origin_note": note,
        "errors": errors,
    }


def register_correlate_handler(
    handlers: _HandlerRegistry,
    *,
    groups: RepoGroupStore,
    edges: CrossRepoEdgeStore,
    datasources: DatasourceStore | None = None,
) -> CorrelateHandler:
    """Register :class:`CorrelateHandler` for :data:`JOB_KIND_GRAPH_CORRELATE`."""
    handler = CorrelateHandler(groups=groups, edges=edges, datasources=datasources)
    handlers.register(JOB_KIND_GRAPH_CORRELATE, handler)
    return handler


def enqueue_correlate_for_repo(
    *,
    jobs: object,
    groups: RepoGroupStore,
    repo_path: Path,
) -> list[str]:
    """Enqueue ``graph.correlate`` for every group containing ``repo_path``.

    ``jobs`` is a :class:`~workgraph.db.JobStore` (typed loosely to avoid cycles).
    Returns group ids enqueued.
    """
    from workgraph.db import JobStore, utcnow_iso

    if not isinstance(jobs, JobStore):
        return []
    try:
        resolved = repo_path.expanduser().resolve()
    except OSError:
        return []
    key = repo_key_for_path(resolved)
    enqueued: list[str] = []
    now = utcnow_iso()
    for group, members in groups.list_groups_with_members():
        matched = False
        for m in members:
            try:
                if Path(m.repo_key).expanduser().resolve() == resolved:
                    matched = True
                    break
            except OSError:
                if m.repo_key == key:
                    matched = True
                    break
        if not matched:
            continue
        payload = json.dumps(
            {"group_id": group.id, "group_name": group.name, "reason": "repo.sync"},
            separators=(",", ":"),
        )
        jobs.enqueue_debounced(
            JOB_KIND_GRAPH_CORRELATE,
            coalesce_key=correlate_coalesce_key(group.id),
            not_before=now,
            payload=payload,
        )
        enqueued.append(group.id)
        logger.info(
            "CORRELATE_QUEUED group=%s id=%s after repo=%s",
            group.name,
            group.id,
            resolved,
        )
    return enqueued
