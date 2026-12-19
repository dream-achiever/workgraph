# SPDX-License-Identifier: Apache-2.0
"""Cross-repo blast radius (Phase 5b): in-repo impact + cross_repo_edges hops."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from workgraph.checkouts import (
    DEFAULT_ROLE,
    check_role,
    roles_by_path,
    roles_for_members,
)
from workgraph.discovery.environments import EnvironmentStore, expected_ref_lines
from workgraph.discovery.groups import RepoGroupStore, repo_key_for_path
from workgraph.graph.codeowners import resolve_repo_owner
from workgraph.graph.models import CrossRepoEdge
from workgraph.graph.ranking import (
    DATASOURCE_HOP_EDGE_TYPE,
    EdgeHop,
    edge_strength,
    hops_from_seed,
    repo_name_from_key,
)
from workgraph.graph.store import CrossRepoEdgeStore, DatasourceStore
from workgraph.plugins import PluginInfo, PluginManager
from workgraph.plugins.codegraph import CODEGRAPH_PLUGIN_NAME, CodeGraphPlugin
from workgraph.plugins.process import ProcessRunner, SubprocessRunner
from workgraph.plugins.verbs import OP_IMPACT


@dataclass(frozen=True, slots=True)
class BlastRadiusRequest:
    """CLI / MCP input for blast-radius."""

    repo: str  # member name or path fragment
    symbol: str
    group_name: str | None = None
    config_path: Path | None = None
    codegraph_binary: str = "codegraph"
    timeout_seconds: float = 60.0
    depth: int = 2
    # Product plan B5.1: keep only hits from checkouts with this role.
    role: str | None = None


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


# Investigation 015 Part 2 step 2: ENV-PAIRED gets the same deterministic-
# evidence confidence contract_match's effective strength sits near
# (identity_key matching is exact, not fuzzy). SHARED RESOURCE at 0.4
# matches change_coupling's existing "real but secondary" tier — a
# judgment call pending real usage data (Investigation 015 weighed 0.4
# against shared_dependency's 0.25 and could not fully resolve it with a
# 3-repo fixture), not a derived number. Revisit once local usage stats
# exist (e.g. a future Phase 12-style `workgraph stats`) rather than
# guessing again from a small fixture.
DATASOURCE_HOP_ENV_PAIRED_CONFIDENCE = 1.0
DATASOURCE_HOP_SHARED_RESOURCE_CONFIDENCE = 0.4


@dataclass(frozen=True, slots=True)
class _RankableDatasourceHop:
    """Adapts one ``DatasourceHop`` to ``mcp.ranking.RankableEdge``'s shape.

    Not a ``CrossRepoEdge`` (Investigation 015 explicitly ruled that out —
    no meaningful ``id``/``group_id``/``generation`` to synthesize). This
    satisfies ``RankableEdge`` structurally; no inheritance needed. Module-
    private: callers only ever see ``EdgeHop`` instances wrapping this via
    ``datasource_hops_to_edge_hops``.
    """

    src_repo_key: str
    dst_repo_key: str
    src_ref: str
    dst_ref: str
    evidence: str
    edge_type: str
    confidence: float


def datasource_hops_to_edge_hops(
    hops: list[DatasourceHop], *, seed_name: str
) -> list[EdgeHop]:
    """Adapt ``DatasourceHop``s into ranking-compatible ``EdgeHop``s.

    Investigation 015 Part 2 step 2/3: reuses ``edge_strength = TYPE_WEIGHT
    [type] * confidence`` unchanged (no new formula) so the result flows
    through ``apply_edge_boosts`` / ``structural_edge_snippets`` exactly
    like a real ``cross_repo_edges`` hop. ``src_ref``/``dst_ref`` carry the
    query-alignable identity (datasource kind+name, neighbor symbol_ref) —
    the same shape Investigation 015's probe used to prove the mechanism.
    """
    out: list[EdgeHop] = []
    for h in hops:
        confidence = (
            DATASOURCE_HOP_ENV_PAIRED_CONFIDENCE
            if h.env_paired
            else DATASOURCE_HOP_SHARED_RESOURCE_CONFIDENCE
        )
        edge = _RankableDatasourceHop(
            src_repo_key=seed_name,
            dst_repo_key=h.neighbor_name,
            src_ref=f"{h.datasource_kind}:{h.datasource_name}",
            dst_ref=h.neighbor_symbol_ref,
            evidence="{}",
            edge_type=DATASOURCE_HOP_EDGE_TYPE,
            confidence=confidence,
        )
        out.append(
            EdgeHop(
                edge=edge,
                neighbor_key=h.neighbor_name,
                neighbor_name=h.neighbor_name,
                strength=edge_strength(DATASOURCE_HOP_EDGE_TYPE, confidence),
            )
        )
    return out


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


def build_blast_radius(
    request: BlastRadiusRequest,
    *,
    groups: RepoGroupStore,
    edges_store: CrossRepoEdgeStore,
    runner: ProcessRunner | None = None,
    datasource_store: DatasourceStore | None = None,
    environment_store: EnvironmentStore | None = None,
    checkout_roles: dict[str, str] | None = None,
) -> str:
    """In-repo CodeGraph impact + cross-repo edge hops (Phase 5b).

    Product plan B5.1: every hit carries the role of the checkout it came
    from (``checkout_roles``: resolved path -> role, read from the group
    store's database when omitted; unregistered checkouts are developer
    checkouts). ``request.role`` keeps only hops into checkouts with that
    role and skips the seed's in-repo impact when the seed has another role.

    ``datasource_store`` (ADR-0032 Surface B), when provided, adds one more
    hop: symbol -> shared datasource -> other group members' references to
    it, labeled ``ENV-PAIRED`` (via ``environment_store``) or ``SHARED
    RESOURCE`` otherwise. When omitted, the section is left out entirely
    (not shown as empty) — this tool did not look, so it does not claim
    there was nothing to find (VISION Principle 7).

    Also always adds a ``## Ownership`` section (Investigation 037):
    each repo's own CODEOWNERS root/catch-all owner, resolved unconditionally
    from ``member_paths`` (no store to gate on) — see ``owners_for_repos``.
    """
    name = request.group_name
    if not name:
        all_g = groups.list_groups()
        if len(all_g) != 1:
            raise ValueError("pass group_name when multiple (or zero) groups exist")
        name = all_g[0].name
    seed_name, seed_path, member_paths = resolve_member_path(
        groups, group_name=name, repo=request.repo
    )
    group = groups.get_by_name(name)
    assert group is not None
    edges = edges_store.list_for_group(group.id)
    role_filter = check_role(request.role)
    roles_by_repo = _member_roles(groups, member_paths, checkout_roles)
    hops = _keep_role(
        hops_from_seed(edges, str(seed_path), seed_name=seed_name),
        roles_by_repo,
        role_filter,
    )
    neighbor_names = sorted({h.neighbor_name for h in hops})

    datasource_hops: list[DatasourceHop] | None = None
    if datasource_store is not None:
        member_names_by_key = {repo_key_for_path(p): p.name for p in member_paths}
        datasource_hops = _keep_role(
            datasource_hops_for_repo(
                datasource_store,
                environment_store,
                seed_repo_key=repo_key_for_path(seed_path),
                member_names_by_key=member_names_by_key,
            ),
            roles_by_repo,
            role_filter,
        )
        neighbor_names = sorted(
            set(neighbor_names) | {h.neighbor_name for h in datasource_hops}
        )

    run = runner or SubprocessRunner()
    cg = CodeGraphPlugin(
        binary=Path(request.codegraph_binary),
        timeout_seconds=request.timeout_seconds,
        runner=run,
    )
    mgr = PluginManager()
    mgr.register(
        PluginInfo(
            name=CODEGRAPH_PLUGIN_NAME,
            command=(str(cg.binary),),
            enabled=True,
        )
    )
    mgr.set_host(CODEGRAPH_PLUGIN_NAME, cg)

    seed_role = roles_by_repo.get(seed_name, DEFAULT_ROLE)
    impact: dict[str, object]
    if role_filter is not None and seed_role != role_filter:
        impact = {
            "ok": False,
            "skipped": (
                f"seed checkout {seed_name} has role={seed_role}, "
                f"not role={role_filter}"
            ),
        }
    else:
        impact = mgr.invoke(
            CODEGRAPH_PLUGIN_NAME,
            OP_IMPACT,
            {
                "path": str(seed_path),
                "symbol": request.symbol,
                "query": request.symbol,
                "json": True,
                "depth": request.depth,
                "timeout_seconds": request.timeout_seconds,
            },
        )

    from workgraph.graph.freshness import edges_snapshot_line, probe_freshness

    seed_freshness = probe_freshness(
        seed_path,
        repo_name=seed_name,
        codegraph_binary=request.codegraph_binary,
    )
    freshness_lines: list[str] = [seed_freshness.as_of_line()]
    member_heads: dict[str, str | None] = {seed_name: seed_freshness.head_sha}
    for p in member_paths:
        if p.name in neighbor_names:
            neighbor_freshness = probe_freshness(
                p, repo_name=p.name, codegraph_binary=request.codegraph_binary
            )
            freshness_lines.append(neighbor_freshness.as_of_line())
            member_heads[p.name] = neighbor_freshness.head_sha

    # ADR-0032 point 4: surface the generation these edges were pinned to
    # (see mcp/server.py's db.read_transaction() wrapping this whole call —
    # group.generation and edges_store.list_for_group() above already read
    # inside that pinned snapshot, so this line is honest about what hops
    # were actually computed from, not a value fetched after the fact).
    freshness_lines.append(
        edges_snapshot_line(
            computed_at=edges_store.latest_computed_at(group.id),
            member_heads=member_heads,
            generation=group.generation,
        )
    )
    shown = {seed_name} | set(neighbor_names)
    freshness_lines.extend(
        expected_ref_lines(
            environment_store, [p for p in member_paths if p.name in shown]
        )
    )
    if role_filter is not None:
        freshness_lines.append(
            role_filter_line(role_filter, member_paths, roles_by_repo)
        )

    owners_by_repo = owners_for_repos(member_paths, {seed_name} | set(neighbor_names))

    return _format_blast(
        group_name=name,
        seed_name=seed_name,
        symbol=request.symbol,
        impact=impact,
        hops=list(hops),
        freshness_lines=freshness_lines,
        seed_freshness=seed_freshness,
        owners_by_repo=owners_by_repo,
        datasource_hops=datasource_hops,
        roles_by_repo=roles_by_repo,
    )


def _member_roles(
    groups: RepoGroupStore,
    member_paths: list[Path],
    checkout_roles: dict[str, str] | None,
) -> dict[str, str]:
    """Member name -> checkout role (B5.1); developer when unregistered."""
    if checkout_roles is None:
        checkout_roles = roles_by_path(groups._db)  # the group store's database
    return roles_for_members(member_paths, checkout_roles)


def _keep_role[H: (EdgeHop, DatasourceHop)](
    hops: list[H], roles_by_repo: dict[str, str], role: str | None
) -> list[H]:
    if role is None:
        return list(hops)
    return [h for h in hops if roles_by_repo.get(h.neighbor_name, DEFAULT_ROLE) == role]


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


def blast_radius_json(
    request: BlastRadiusRequest,
    *,
    groups: RepoGroupStore,
    edges_store: CrossRepoEdgeStore,
    runner: ProcessRunner | None = None,
    datasource_store: DatasourceStore | None = None,
    environment_store: EnvironmentStore | None = None,
    checkout_roles: dict[str, str] | None = None,
) -> dict[str, object]:
    """JSON payload for ``workgraph graph blast-radius --json``.

    ``datasource_hops`` key (ADR-0032 Surface B) is present only when
    ``datasource_store`` is passed — its absence, not an empty list, is how
    this payload stays honest about "we didn't look" vs. "we looked and
    found nothing" (VISION Principle 7), mirroring the text renderer's
    section-omission behavior.
    """
    name = request.group_name
    if not name:
        all_g = groups.list_groups()
        if len(all_g) != 1:
            raise ValueError("pass group_name when multiple (or zero) groups exist")
        name = all_g[0].name
    seed_name, seed_path, member_paths = resolve_member_path(
        groups, group_name=name, repo=request.repo
    )
    group = groups.get_by_name(name)
    assert group is not None
    edges = edges_store.list_for_group(group.id)
    role_filter = check_role(request.role)
    roles_by_repo = _member_roles(groups, member_paths, checkout_roles)
    hops = _keep_role(
        hops_from_seed(edges, str(seed_path), seed_name=seed_name),
        roles_by_repo,
        role_filter,
    )

    datasource_hops: list[DatasourceHop] | None = None
    if datasource_store is not None:
        member_names_by_key = {repo_key_for_path(p): p.name for p in member_paths}
        datasource_hops = _keep_role(
            datasource_hops_for_repo(
                datasource_store,
                environment_store,
                seed_repo_key=repo_key_for_path(seed_path),
                member_names_by_key=member_names_by_key,
            ),
            roles_by_repo,
            role_filter,
        )

    run = runner or SubprocessRunner()
    cg = CodeGraphPlugin(
        binary=Path(request.codegraph_binary),
        timeout_seconds=request.timeout_seconds,
        runner=run,
    )
    mgr = PluginManager()
    mgr.register(
        PluginInfo(name=CODEGRAPH_PLUGIN_NAME, command=(str(cg.binary),), enabled=True)
    )
    mgr.set_host(CODEGRAPH_PLUGIN_NAME, cg)
    seed_role = roles_by_repo.get(seed_name, DEFAULT_ROLE)
    skipped: str | None = None
    impact: dict[str, object]
    if role_filter is not None and seed_role != role_filter:
        skipped = (
            f"seed checkout {seed_name} has role={seed_role}, not role={role_filter}"
        )
        impact = {"ok": False}
    else:
        impact = mgr.invoke(
            CODEGRAPH_PLUGIN_NAME,
            OP_IMPACT,
            {
                "path": str(seed_path),
                "symbol": request.symbol,
                "query": request.symbol,
                "json": True,
                "depth": request.depth,
                "timeout_seconds": request.timeout_seconds,
            },
        )
    in_repo: dict[str, object] = {
        "ok": impact.get("ok"),
        "stdout": impact.get("stdout"),
        "error": impact.get("error"),
        "source": "cli",
        "provider": "codegraph",
        "operation": OP_IMPACT,
        "role": seed_role,
    }
    if skipped:
        in_repo["skipped"] = skipped
    result: dict[str, object] = {
        "group": name,
        "repo": seed_name,
        "symbol": request.symbol,
        "role": seed_role,
        "role_filter": role_filter,
        "in_repo_impact": in_repo,
        "cross_repo_hops": [
            {
                "neighbor": h.neighbor_name,
                "role": roles_by_repo.get(h.neighbor_name, DEFAULT_ROLE),
                "edge_type": h.edge.edge_type,
                "confidence": h.edge.confidence,
                "src_ref": h.edge.src_ref,
                "dst_ref": h.edge.dst_ref,
                "source": "edge_store",
            }
            for h in hops
        ],
    }
    if datasource_hops is not None:
        result["datasource_hops"] = [
            {
                "neighbor": dh.neighbor_name,
                "role": roles_by_repo.get(dh.neighbor_name, DEFAULT_ROLE),
                "datasource_kind": dh.datasource_kind,
                "datasource_name": dh.datasource_name,
                "symbol_ref": dh.neighbor_symbol_ref,
                "env_paired": dh.env_paired,
                "label": (
                    "ENV-PAIRED"
                    if dh.env_paired
                    else "SHARED RESOURCE - different environment pairing"
                ),
                "source": "edge_store",
            }
            for dh in datasource_hops
        ]
    return result


def _format_blast(
    *,
    group_name: str,
    seed_name: str,
    symbol: str,
    impact: dict[str, object],
    hops: list[EdgeHop],
    freshness_lines: list[str],
    owners_by_repo: dict[str, str | None],
    seed_freshness: object | None = None,
    datasource_hops: list[DatasourceHop] | None = None,
    roles_by_repo: dict[str, str] | None = None,
) -> str:
    from workgraph.graph.freshness import RepoFreshness, stale_impact_warning_lines

    def role_of(repo: str) -> str:
        if roles_by_repo is None:
            return ""
        return f" role={roles_by_repo.get(repo, DEFAULT_ROLE)}"

    lines = [
        f"workgraph_blast_radius group={group_name} repo={seed_name} symbol={symbol!r}"
        + role_of(seed_name),
        "",
        "## Freshness (ADR-0017 — commit-only sync)",
        *freshness_lines,
        "",
    ]
    if isinstance(seed_freshness, RepoFreshness):
        lines.extend(stale_impact_warning_lines(seed_freshness, symbol=symbol))
    lines.append("## In-repo impact (source=cli provider=codegraph operation=impact)")
    if impact.get("skipped"):
        lines.append(f"(skipped: {impact.get('skipped')})")
    elif impact.get("ok"):
        raw = str(impact.get("stdout") or "").strip()
        if raw:
            try:
                data = json.loads(raw)
                lines.append(json.dumps(data, indent=2)[:12_000])
            except json.JSONDecodeError:
                lines.append(raw[:12_000])
        else:
            lines.append("(empty impact output)")
    else:
        lines.append(f"(impact failed: {impact.get('error')})")

    lines.append("")
    lines.append("## Cross-repo hops (source=edge_store)")
    if not hops:
        lines.append("(no cross_repo_edges from this repo)")
    else:
        by_neighbor: dict[str, list[EdgeHop]] = {}
        for h in hops:
            by_neighbor.setdefault(h.neighbor_name, []).append(h)
        for neighbor in sorted(by_neighbor):
            lines.append(f"### {neighbor}{role_of(neighbor)}")
            ranked = sorted(by_neighbor[neighbor], key=lambda x: -x.strength)[:8]
            for h in ranked:
                edge = h.edge
                lines.append(
                    f"[cross_repo_edge source=edge_store type={edge.edge_type} "
                    f"confidence={edge.confidence:.2f}{role_of(neighbor)}]"
                )
                lines.append(f"src_ref={edge.src_ref}")
                lines.append(f"dst_ref={edge.dst_ref}")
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
                lines.append(f"### {neighbor}{role_of(neighbor)}")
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
                        f"name={dh.datasource_name} {label}{role_of(neighbor)}]"
                    )
                    lines.append(f"symbol_ref={dh.neighbor_symbol_ref}")
                    lines.append("")

    lines.extend(_ownership_section_lines(owners_by_repo, seed_name=seed_name))
    return "\n".join(lines).rstrip() + "\n"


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
