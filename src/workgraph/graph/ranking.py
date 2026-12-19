# SPDX-License-Identifier: Apache-2.0
"""Decision 026 — edge-aware ranking + fan-out prune helpers."""

from __future__ import annotations

import contextlib
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from workgraph.graph.merge import Snippet, lexical_score
from workgraph.graph.models import (
    EDGE_TYPE_CHANGE_COUPLING,
    EDGE_TYPE_CONFIG_REFERENCE,
    EDGE_TYPE_CONTRACT_MATCH,
    EDGE_TYPE_SHARED_DEPENDENCY,
    CrossRepoEdge,
)

# Finer split for edge-ref alignment (paths/keys use / : . = which lexical
# tokenize keeps glued together — see Decision 026 align notes).
_ALIGN_SPLIT = re.compile(r"[^a-zA-Z0-9]+")


def align_tokenize(text: str) -> set[str]:
    return {t.lower() for t in _ALIGN_SPLIT.split(text) if len(t) > 1}


class RankableEdge(Protocol):
    """Structural shape this module's edge-aware ranking actually reads.

    ``CrossRepoEdge`` satisfies this already (no changes to it needed).
    Investigation 015 Part 2 step 2: a ``DatasourceHop`` (``graph/
    blast_radius.py``) is not a ``CrossRepoEdge`` — it has no ``id``/
    ``group_id``/``generation``, and synthesizing those to force-fit it
    would be a modeling lie that leaks into ``edges_snapshot_line``'s
    generation-pinning honesty. Read every function below before adding
    this: none of them ever touch ``id``/``group_id``/``generation``/
    ``computed_at`` — only the seven attributes here — so a narrow
    Protocol (not a wrapper duplicating ``CrossRepoEdge``, not coercion
    into it) is the accurate shape. ``graph/blast_radius.py`` adapts a
    ``DatasourceHop`` into a small concrete class satisfying this
    structurally, with no import back into this module (would cycle —
    ``blast_radius.py`` already imports from here).

    Declared as read-only ``@property`` members, not plain attributes:
    both real implementations (``CrossRepoEdge``, the datasource adapter)
    are frozen dataclasses, and a plain attribute in a ``Protocol`` implies
    read *and write* access, which a frozen dataclass's attributes don't
    structurally satisfy.
    """

    @property
    def src_repo_key(self) -> str: ...
    @property
    def dst_repo_key(self) -> str: ...
    @property
    def src_ref(self) -> str: ...
    @property
    def dst_ref(self) -> str: ...
    @property
    def evidence(self) -> str: ...
    @property
    def edge_type(self) -> str: ...
    @property
    def confidence(self) -> float: ...


# Decision 026 section 2 — type weight * confidence.
TYPE_WEIGHT: dict[str, float] = {
    EDGE_TYPE_CONFIG_REFERENCE: 1.00,
    EDGE_TYPE_CONTRACT_MATCH: 1.00,
    EDGE_TYPE_SHARED_DEPENDENCY: 0.25,
    EDGE_TYPE_CHANGE_COUPLING: 0.40,
    # ADR-0032 Surface B / Investigation 015: not a real cross_repo_edges
    # value (never written to that table — datasource hops are computed
    # from datasources/datasource_references, not persisted as edges).
    # 1.00 because identity_key matching is deterministic evidence, the
    # same tier config_reference/contract_match already occupy — not
    # fuzzy like shared_dependency or heuristic like change_coupling.
    # ENV-PAIRED vs SHARED RESOURCE is carried via `confidence`, not a
    # second TYPE_WEIGHT entry — see DATASOURCE_HOP_EDGE_TYPE and
    # graph/blast_radius.py's confidence constants.
    "datasource_hop": 1.00,
}

# Ranking-only pseudo edge_type for a DatasourceHop adapted into a
# RankableEdge (Investigation 015). Never a real cross_repo_edges.edge_type
# value — kept here (not graph/models.py) because it is not one.
DATASOURCE_HOP_EDGE_TYPE = "datasource_hop"

# Tokens too generic to count alone toward edge↔snippet alignment.
_ALIGN_STOP = frozenset(
    {
        "src",
        "main",
        "java",
        "resources",
        "properties",
        "application",
        "stream",
        "config",
        "configuration",
        "cable",
        "git",
        "com",
        "dt",
        "cms",
        "json",
        "xml",
        "yml",
        "yaml",
        "test",
        "prod",
        "nonprod",
        "file",
        "line",
        "key",
        "raw",
        "path",
        "ref",
        "type",
        "confidence",
        "evidence",
        "dps",
        "api",
        "url",
        "http",
        "https",
    }
)


def _meaningful(tokens: set[str]) -> set[str]:
    return {t for t in tokens if t not in _ALIGN_STOP and len(t) > 2}


# Cap structural edge snippets injected into the merge (Decision 026 §5).
MAX_STRUCTURAL_SNIPPETS = 12


@dataclass(frozen=True, slots=True)
class EdgeHop:
    """One undirected 1-hop from the seed repo.

    ``edge`` is typed ``RankableEdge`` (structural), not ``CrossRepoEdge``,
    so a datasource-hop adapter (``graph/blast_radius.py``) can flow through
    unchanged (Investigation 015). ``CrossRepoEdge`` still satisfies it.
    """

    edge: RankableEdge
    neighbor_key: str
    neighbor_name: str
    strength: float


def edge_strength(edge_type: str, confidence: float) -> float:
    """Decision 026: TYPE_WEIGHT[type] * confidence."""
    weight = TYPE_WEIGHT.get(edge_type, 0.0)
    return weight * float(confidence)


def repo_name_from_key(repo_key: str) -> str:
    return Path(repo_key).name


def hops_from_seed(
    edges: Sequence[CrossRepoEdge],
    seed_key: str,
    *,
    seed_name: str | None = None,
) -> list[EdgeHop]:
    """Undirected 1-hop edges touching the seed (Decision 026 §3)."""
    name = seed_name or repo_name_from_key(seed_key)
    seed_keys = {seed_key}
    with contextlib.suppress(OSError):
        seed_keys.add(str(Path(seed_key).expanduser().resolve()))

    out: list[EdgeHop] = []
    for edge in edges:
        src_n = repo_name_from_key(edge.src_repo_key)
        dst_n = repo_name_from_key(edge.dst_repo_key)
        src_hit = edge.src_repo_key in seed_keys or src_n == name
        dst_hit = edge.dst_repo_key in seed_keys or dst_n == name
        if src_hit and not dst_hit:
            neighbor_key, neighbor_name = edge.dst_repo_key, dst_n
        elif dst_hit and not src_hit:
            neighbor_key, neighbor_name = edge.src_repo_key, src_n
        elif src_hit and dst_hit:
            # Degenerate self-pair; skip for hop expansion.
            continue
        else:
            continue
        out.append(
            EdgeHop(
                edge=edge,
                neighbor_key=neighbor_key,
                neighbor_name=neighbor_name,
                strength=edge_strength(edge.edge_type, edge.confidence),
            )
        )
    return out


def prune_member_paths(
    member_paths: Sequence[Path],
    *,
    seed_path: Path,
    edges: Sequence[CrossRepoEdge],
    datasource_neighbor_names: set[str] | None = None,
) -> list[Path]:
    """Keep seed + 1-hop neighbors (cross_repo_edges + datasource hops);
    full group if seed has no cross_repo_edges at all.

    ``datasource_neighbor_names`` (ADR-0032 Surface B, Investigation 015
    Part 2 step 1): group members coupled to the seed only through a
    shared datasource, with no ``cross_repo_edges`` row at all. Kept as a
    separate, explicitly-typed input rather than synthesizing a fake
    ``CrossRepoEdge`` — Investigation 015 ruled that out (meaningless
    ``id``/``group_id``/``generation`` fields; complicates
    ``edges_snapshot_line``'s honesty). Deliberately does **not** touch the
    "no hops -> full group" fallback below: when the seed has zero
    ``cross_repo_edges``, prune already doesn't restrict fan-out at all
    (Investigation 015 Scenario A, confirmed empirically) — a
    datasource-only neighbor is already included there with no change
    needed; this parameter only matters once the seed has at least one
    real edge and prune would otherwise exclude the datasource-only
    neighbor (Investigation 015 Scenario B, confirmed empirically).

    Decision 026 §3.
    """
    seed_resolved = seed_path.resolve()
    hops = hops_from_seed(edges, str(seed_resolved), seed_name=seed_resolved.name)
    if not hops:
        return list(member_paths)

    allowed_names = (
        {seed_resolved.name}
        | {h.neighbor_name for h in hops}
        | (datasource_neighbor_names or set())
    )
    seen: set[Path] = set()
    out: list[Path] = []
    for p in member_paths:
        if p.name not in allowed_names:
            continue
        key = p.resolve()
        if key in seen:
            continue
        seen.add(key)
        out.append(p)
    if seed_resolved not in seen:
        out.insert(0, seed_resolved)
    return out


def _distinctive_ref_tokens(edge: RankableEdge) -> set[str]:
    """Tokens from src_ref/dst_ref excluding bare endpoint repo names.

    Evidence JSON is ignored here — its schema keys (``file``, ``line``, …)
    are too generic and leak into unrelated snippets (Investigation 005).
    Bare name overlap (query says "binder") must not boost unrelated binder
    DTO noise.
    """
    endpoint_names = {
        repo_name_from_key(edge.src_repo_key).lower(),
        repo_name_from_key(edge.dst_repo_key).lower(),
    }
    # Also drop hyphen-split name parts (campaign-dps → dps).
    for name in list(endpoint_names):
        endpoint_names.update(p for p in name.split("-") if p)
    refs = align_tokenize(edge.src_ref) | align_tokenize(edge.dst_ref)
    return {t for t in refs if t not in endpoint_names}


def edge_aligns(
    edge: RankableEdge,
    *,
    query: str,
    text: str,
    require_text: bool = False,
) -> bool:
    """True when distinctive edge ref tokens overlap the alignment pool.

    When ``require_text`` is True (boost path), only snippet text counts, and
    an exact query echo (CLI explore headers often repeat the question) is
    stripped first so binder DTO noise cannot inherit ``supported.clients``
    from the query string alone. Generic path tokens (``cable``, ``stream``,
    …) are stop-listed; alignment needs ≥2 meaningful overlaps (or one token
    of length ≥12) so ``import com.cable.core.Cable`` alone cannot boost.
    Structural injection passes ``text=""`` so the pool is query tokens only
    (Decision 026 §5 / Investigation 023 / R22) — feeding the edge's own
    blurb back as ``text`` made every content-ful edge self-align.

    An edge with no distinctive ref tokens (e.g. a generic
    ``application.config=<repo>`` property, all signal excluded as a bare
    endpoint name) never aligns — there used to be a fallback to raw
    ``_edge_tokens()`` here, but that reintroduced exactly the endpoint-name
    and evidence-JSON-schema noise ``_distinctive_ref_tokens`` exists to
    exclude, spuriously boosting topically unrelated snippets to score=1.00
    (Investigation 021).
    """
    distinctive = _meaningful(_distinctive_ref_tokens(edge))
    if not distinctive:
        return False
    if require_text:
        cleaned = text.replace(query, " ") if query else text
        pool = _meaningful(align_tokenize(cleaned))
    else:
        pool = _meaningful(align_tokenize(query) | align_tokenize(text))
    hit = distinctive & pool
    if not hit:
        return False
    if any(len(t) >= 12 for t in hit):
        return True
    return len(hit) >= 2


def edge_boost_for_snippet(
    *,
    repo_name: str,
    text: str,
    query: str,
    seed_name: str,
    hops: Sequence[EdgeHop],
) -> float:
    """Max aligned edge_strength among 1-hop edges touching this snippet repo."""
    best = 0.0
    for hop in hops:
        edge = hop.edge
        endpoints = {
            repo_name_from_key(edge.src_repo_key),
            repo_name_from_key(edge.dst_repo_key),
        }
        if seed_name not in endpoints:
            continue
        if repo_name not in endpoints:
            continue
        if not edge_aligns(edge, query=query, text=text, require_text=True):
            continue
        if hop.strength > best:
            best = hop.strength
    return best


def structural_edge_snippets(
    hops: Sequence[EdgeHop],
    *,
    query: str,
    seed_name: str,
) -> list[Snippet]:
    """Inject cross_repo_edge evidence snippets (Decision 026 §5).

    Alignment is query-only (``text=""``): the snippet body is still built
    from the edge's refs, but those refs must not also fill the alignment
    pool or every content-ful edge self-injects (Investigation 023 / R22).
    Initial ``Snippet.score`` is ``lexical_score(query, text)`` — not
    ``hop.strength`` — so ``apply_edge_boosts``'s ``max(s.score, lexical) +
    boost`` does not auto-double a legitimately query-aligned injection
    against its own blurb.
    """
    del seed_name  # reserved for callers; attribution uses src for config edges
    candidates: list[tuple[float, Snippet, tuple[str, str, str]]] = []
    for hop in hops:
        edge = hop.edge
        src_name = repo_name_from_key(edge.src_repo_key)
        dst_name = repo_name_from_key(edge.dst_repo_key)
        text = (
            f"{edge.edge_type} confidence={edge.confidence:.2f}\n"
            f"{src_name} → {dst_name}\n"
            f"src_ref={edge.src_ref}\n"
            f"dst_ref={edge.dst_ref}"
        )
        if not edge_aligns(edge, query=query, text=""):
            continue
        # Prefer src for config_reference (evidence lives in the consumer).
        if edge.edge_type == EDGE_TYPE_CONFIG_REFERENCE:
            repo = src_name
        else:
            repo = hop.neighbor_name
        key = (edge.edge_type, edge.src_ref, edge.dst_ref)
        candidates.append(
            (
                hop.strength,
                Snippet(
                    repo=repo,
                    provider="cross_repo_edge",
                    text=text,
                    score=lexical_score(query, text),
                ),
                key,
            )
        )
    candidates.sort(key=lambda x: (-x[0], x[2][0], x[2][1]))
    seen: set[tuple[str, str, str]] = set()
    out: list[Snippet] = []
    for _strength, snippet, key in candidates:
        if key in seen:
            continue
        seen.add(key)
        out.append(snippet)
        if len(out) >= MAX_STRUCTURAL_SNIPPETS:
            break
    return out


def apply_edge_boosts(
    snippets: Iterable[Snippet],
    *,
    query: str,
    seed_name: str,
    hops: Sequence[EdgeHop],
) -> list[Snippet]:
    """Return snippets with ``final_score = lexical + edge_boost`` (Decision 026 §4)."""
    out: list[Snippet] = []
    for s in snippets:
        lexical = max(s.score, lexical_score(query, s.text))
        boost = edge_boost_for_snippet(
            repo_name=s.repo,
            text=s.text,
            query=query,
            seed_name=seed_name,
            hops=hops,
        )
        out.append(
            Snippet(
                repo=s.repo,
                provider=s.provider,
                text=s.text,
                score=lexical + boost,
            )
        )
    return out
