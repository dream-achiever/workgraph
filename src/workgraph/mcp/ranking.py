# SPDX-License-Identifier: Apache-2.0
"""Decision 026 — edge-aware ranking + fan-out prune helpers."""

from __future__ import annotations

import contextlib
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from workgraph.graph.models import (
    EDGE_TYPE_CHANGE_COUPLING,
    EDGE_TYPE_CONFIG_REFERENCE,
    EDGE_TYPE_CONTRACT_MATCH,
    EDGE_TYPE_SHARED_DEPENDENCY,
    CrossRepoEdge,
)
from workgraph.mcp.merge import Snippet, lexical_score

# Finer split for edge-ref alignment (paths/keys use / : . = which lexical
# tokenize keeps glued together — see Decision 026 align notes).
_ALIGN_SPLIT = re.compile(r"[^a-zA-Z0-9]+")


def align_tokenize(text: str) -> set[str]:
    return {t.lower() for t in _ALIGN_SPLIT.split(text) if len(t) > 1}


# Decision 026 section 2 — type weight * confidence.
TYPE_WEIGHT: dict[str, float] = {
    EDGE_TYPE_CONFIG_REFERENCE: 1.00,
    EDGE_TYPE_CONTRACT_MATCH: 1.00,
    EDGE_TYPE_SHARED_DEPENDENCY: 0.25,
    EDGE_TYPE_CHANGE_COUPLING: 0.40,
}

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
    """One undirected 1-hop from the seed repo."""

    edge: CrossRepoEdge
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
) -> list[Path]:
    """Keep seed + 1-hop neighbors; full group if seed has no edges.

    Decision 026 §3.
    """
    seed_resolved = seed_path.resolve()
    hops = hops_from_seed(edges, str(seed_resolved), seed_name=seed_resolved.name)
    if not hops:
        return list(member_paths)

    allowed_names = {seed_resolved.name} | {h.neighbor_name for h in hops}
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


def _edge_tokens(edge: CrossRepoEdge) -> set[str]:
    parts = [
        edge.src_ref,
        edge.dst_ref,
        edge.evidence,
        repo_name_from_key(edge.src_repo_key),
        repo_name_from_key(edge.dst_repo_key),
        edge.edge_type,
    ]
    tokens: set[str] = set()
    for part in parts:
        tokens |= align_tokenize(part)
    return tokens


def _distinctive_ref_tokens(edge: CrossRepoEdge) -> set[str]:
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
    edge: CrossRepoEdge,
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
    Structural injection uses query+text so edges matching the question emit.
    """
    distinctive = _meaningful(_distinctive_ref_tokens(edge))
    if not distinctive:
        distinctive = _meaningful(_edge_tokens(edge))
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
    """Inject cross_repo_edge evidence snippets (Decision 026 §5)."""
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
        if not edge_aligns(edge, query=query, text=text):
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
                    score=hop.strength,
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
