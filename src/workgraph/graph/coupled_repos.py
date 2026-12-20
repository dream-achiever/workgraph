# SPDX-License-Identifier: Apache-2.0
"""Coupled repos: which repos share a datasource or an owner with a repo, and
their text report.

Split out of :mod:`workgraph.graph.blast_radius` (ADR-0105), which imports
these names back, so its old names keep working."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from workgraph.discovery.environments import EnvironmentStore
from workgraph.discovery.groups import RepoGroupStore, repo_key_for_path
from workgraph.graph.codeowners import resolve_repo_owner
from workgraph.graph.models import CrossRepoEdge
from workgraph.graph.ranking import (
    repo_name_from_key,
)
from workgraph.graph.store import CrossRepoEdgeStore, DatasourceStore


def resolve_member_path(
    groups: RepoGroupStore,
    *,
    group_name: str,
    repo: str,
) -> tuple[str, Path, list[Path]]:
    """Return (repo_name, seed_path, all_member_paths) for a group member."""
    members = groups.list_members(group_name)
    paths: list[Path] = []
    match: Path | None = None
    match_name: str | None = None
    needle = repo.strip().rstrip("/")
    for m in members:
        p = Path(m.repo_key).expanduser().resolve()
        paths.append(p)
        if p.name == needle or str(p) == needle or needle in str(p):
            match = p
            match_name = p.name
    if match is None or match_name is None:
        names = ", ".join(sorted(Path(m.repo_key).name for m in members))
        raise KeyError(f"repo {repo!r} not in group {group_name!r} (members: {names})")
    return match_name, match, paths


@dataclass(frozen=True, slots=True)
class DatasourceHop:
    """One other group member's reference to a datasource the seed also
    references (ADR-0032 Surface B: symbol -> datasource -> other repo).
    """

    datasource_kind: str
    datasource_name: str
    neighbor_name: str
    neighbor_symbol_ref: str
    env_paired: bool


def datasource_hops_for_repo(
    datasource_store: DatasourceStore,
    environment_store: EnvironmentStore | None,
    *,
    seed_repo_key: str,
    member_names_by_key: dict[str, str],
) -> list[DatasourceHop]:
    """Datasource hops from ``seed_repo_key`` to other group members.

    Stays group-scoped like every other blast-radius hop: a repo that
    references the same datasource but is not in ``member_names_by_key``
    (i.e. not this group) is not surfaced here. Cross-environment hits are
    still returned (never suppressed) — only labeled ``env_paired=False``.
    """
    seed_env_ids = (
        environment_store.environment_ids_for_repo(seed_repo_key)
        if environment_store is not None
        else set()
    )
    hops: list[DatasourceHop] = []
    for ds_id in datasource_store.datasource_ids_for_repo(seed_repo_key):
        ds = datasource_store.get_datasource(ds_id)
        for ref in datasource_store.references_for_datasource(ds_id):
            if ref.repo_key == seed_repo_key:
                continue
            neighbor_name = member_names_by_key.get(ref.repo_key)
            if neighbor_name is None:
                continue
            neighbor_env_ids = (
                environment_store.environment_ids_for_repo(ref.repo_key)
                if environment_store is not None
                else set()
            )
            hops.append(
                DatasourceHop(
                    datasource_kind=ds.kind,
                    datasource_name=ds.name,
                    neighbor_name=neighbor_name,
                    neighbor_symbol_ref=ref.symbol_ref,
                    env_paired=bool(seed_env_ids & neighbor_env_ids),
                )
            )
    return hops


def coupled_edges_for_repo(
    edges: list[CrossRepoEdge],
    *,
    seed_name: str,
) -> list[CrossRepoEdge]:
    """Edges with one endpoint = seed (undirected)."""
    out: list[CrossRepoEdge] = []
    for e in edges:
        if (
            repo_name_from_key(e.src_repo_key) == seed_name
            or repo_name_from_key(e.dst_repo_key) == seed_name
        ):
            out.append(e)
    return out


def owners_for_repos(
    member_paths: list[Path], names: set[str]
) -> dict[str, str | None]:
    """Resolve each named member's own CODEOWNERS default owner (Investigation 037).

    Unlike ``datasource_store``, this needs no DB/store dependency — only
    ``member_paths``, already unconditionally available to every caller via
    ``resolve_member_path`` — so it is computed unconditionally, not gated
    behind an optional parameter. ``names`` is typically ``{seed_name} |
    neighbor_names``: only repos actually mentioned in the current response
    need resolving.
    """
    return {p.name: resolve_repo_owner(p) for p in member_paths if p.name in names}


def _ownership_section_lines(
    owners_by_repo: dict[str, str | None], *, seed_name: str
) -> list[str]:
    """``## Ownership`` section lines: seed first, then neighbors sorted.

    Always rendered (never omitted like ``datasource_hops``) — CODEOWNERS
    resolution is unconditional, so there is no "did we look" ambiguity to
    preserve via section omission; a repo with no CODEOWNERS file gets an
    explicit ``(no CODEOWNERS found)`` line instead (VISION Principle 7).
    """
    lines = ["", "## Ownership (source=local_file)"]
    ordered = [seed_name, *sorted(n for n in owners_by_repo if n != seed_name)]
    for name in ordered:
        lines.append(f"### {name}")
        owner = owners_by_repo.get(name)
        if owner:
            lines.append(f"[ownership source=local_file owner={owner}]")
        else:
            lines.append("(no CODEOWNERS found)")
        lines.append("")
    return lines


def format_coupled_repos(
    *,
    group_name: str,
    seed_name: str,
    edges: list[CrossRepoEdge],
    freshness_lines: list[str],
    owners_by_repo: dict[str, str | None],
    datasource_hops: list[DatasourceHop] | None = None,
) -> str:
    """Human-readable coupled-repos listing with provenance.

    ``datasource_hops`` (ADR-0032 Surface B), when provided, adds a second
    "coupled via shared datasource" section — a repo can be coupled to the
    seed only through a shared Mongo/Kafka identity, with no direct
    ``cross_repo_edges`` row at all, and that coupling must still be
    surfaced (never silently dropped just because the first section is
    empty). ``None`` omits the section entirely rather than showing it
    empty — mirrors ``build_blast_radius``'s honesty posture.

    ``owners_by_repo`` (Investigation 037) always adds a third ``##
    Ownership`` section — see ``_ownership_section_lines``.
    """
    lines = [
        f"workgraph_coupled_repos group={group_name} repo={seed_name}",
        "",
        "## Freshness (ADR-0017 — commit-only sync)",
        *freshness_lines,
        "",
        "## Coupled repos (source=edge_store)",
    ]
    if not edges:
        lines.append("(no cross_repo_edges touch this repo)")
    else:
        by_neighbor: dict[str, list[CrossRepoEdge]] = {}
        for e in edges:
            src = repo_name_from_key(e.src_repo_key)
            dst = repo_name_from_key(e.dst_repo_key)
            other = dst if src == seed_name else src
            by_neighbor.setdefault(other, []).append(e)
        for neighbor in sorted(by_neighbor):
            lines.append(f"### {neighbor}")
            for e in sorted(
                by_neighbor[neighbor],
                key=lambda x: (-x.confidence, x.edge_type, x.src_ref),
            ):
                lines.append(
                    f"[cross_repo_edge source=edge_store type={e.edge_type} "
                    f"confidence={e.confidence:.2f}]"
                )
                lines.append(f"src_ref={e.src_ref}")
                lines.append(f"dst_ref={e.dst_ref}")
                lines.append("")

    if datasource_hops is not None:
        lines.append("")
        lines.append(
            "## Shared-datasource hops (source=edge_store, ADR-0032 Surface B)"
        )
        if not datasource_hops:
            lines.append("(no shared-datasource hops)")
        else:
            by_neighbor_ds: dict[str, list[DatasourceHop]] = {}
            for dh in datasource_hops:
                by_neighbor_ds.setdefault(dh.neighbor_name, []).append(dh)
            for neighbor in sorted(by_neighbor_ds):
                lines.append(f"### {neighbor}")
                for dh in sorted(
                    by_neighbor_ds[neighbor],
                    key=lambda x: (x.datasource_kind, x.datasource_name),
                ):
                    label = (
                        "ENV-PAIRED"
                        if dh.env_paired
                        else "SHARED RESOURCE - different environment pairing"
                    )
                    lines.append(
                        f"[datasource_hop source=edge_store kind={dh.datasource_kind} "
                        f"name={dh.datasource_name} {label}]"
                    )
                    lines.append(f"symbol_ref={dh.neighbor_symbol_ref}")
                    lines.append("")

    lines.extend(_ownership_section_lines(owners_by_repo, seed_name=seed_name))
    return "\n".join(lines).rstrip() + "\n"


def build_coupled_repos(
    *,
    repo: str,
    group_name: str | None,
    groups: RepoGroupStore,
    edges_store: CrossRepoEdgeStore,
    codegraph_binary: str = "codegraph",
    datasource_store: DatasourceStore | None = None,
    environment_store: EnvironmentStore | None = None,
) -> str:
    """List repos coupled to ``repo`` (MCP / CLI helper).

    ``datasource_store`` (ADR-0032 Surface B), when provided, also surfaces
    coupling that exists *only* through a shared datasource — a repo with no
    direct ``cross_repo_edges`` row to the seed at all is otherwise invisible
    to this tool, which would be exactly the silent-drop failure Surface B
    exists to prevent. Labeled the same way ``build_blast_radius`` labels it
    (``ENV-PAIRED`` / ``SHARED RESOURCE - different environment pairing``).
    When omitted, the section is left out entirely (VISION Principle 7).

    Also always adds a ``## Ownership`` section (Investigation 037) — see
    ``build_blast_radius``.
    """
    name = group_name
    if not name:
        all_g = groups.list_groups()
        if len(all_g) != 1:
            raise ValueError("pass group_name when multiple (or zero) groups exist")
        name = all_g[0].name
    seed_name, seed_path, member_paths = resolve_member_path(
        groups, group_name=name, repo=repo
    )
    group = groups.get_by_name(name)
    assert group is not None
    edges = coupled_edges_for_repo(
        edges_store.list_for_group(group.id), seed_name=seed_name
    )

    from workgraph.graph.freshness import edges_snapshot_line, probe_freshness

    # Every edge's src_ref/dst_ref pins a specific commit in the *neighbor*
    # repo, not just the seed — so, unlike a tool that only ever inspects the
    # seed's own code, staleness here is a neighbor-repo question too. Probe
    # every neighbor that actually appears in the listed edges (mirroring
    # build_blast_radius's member_heads), not just the seed.
    neighbor_names = set(
        {repo_name_from_key(e.src_repo_key) for e in edges}
        | {repo_name_from_key(e.dst_repo_key) for e in edges} - {seed_name}
    )

    datasource_hops: list[DatasourceHop] | None = None
    if datasource_store is not None:
        member_names_by_key = {repo_key_for_path(p): p.name for p in member_paths}
        datasource_hops = datasource_hops_for_repo(
            datasource_store,
            environment_store,
            seed_repo_key=repo_key_for_path(seed_path),
            member_names_by_key=member_names_by_key,
        )
        neighbor_names |= {h.neighbor_name for h in datasource_hops}

    seed_freshness = probe_freshness(
        seed_path, repo_name=seed_name, codegraph_binary=codegraph_binary
    )
    freshness_lines: list[str] = [seed_freshness.as_of_line()]
    member_heads: dict[str, str | None] = {seed_name: seed_freshness.head_sha}
    for p in member_paths:
        if p.name in neighbor_names:
            neighbor_freshness = probe_freshness(
                p, repo_name=p.name, codegraph_binary=codegraph_binary
            )
            freshness_lines.append(neighbor_freshness.as_of_line())
            member_heads[p.name] = neighbor_freshness.head_sha

    # ADR-0032 point 4: bring coupled_repos to blast_radius's honesty
    # standard (computed_at + generation + member HEADs). This is a second
    # cross_repo_edges read (latest_computed_at) alongside the list_for_group
    # read above — callers must wrap the whole tool body in
    # db.read_transaction() (see mcp/server.py) so the two reads can't
    # straddle a mid-call correlate_group publish. The datasource_store
    # reads above sit inside that same wrap too (no generation column on
    # those tables, but reading them alongside the pinned cross_repo_edges
    # reads still keeps the whole response to one point-in-time view).
    freshness_lines.append(
        edges_snapshot_line(
            computed_at=edges_store.latest_computed_at(group.id),
            member_heads=member_heads,
            generation=group.generation,
        )
    )

    owners_by_repo = owners_for_repos(member_paths, {seed_name} | neighbor_names)

    return format_coupled_repos(
        group_name=name,
        seed_name=seed_name,
        edges=edges,
        freshness_lines=freshness_lines,
        owners_by_repo=owners_by_repo,
        datasource_hops=datasource_hops,
    )
