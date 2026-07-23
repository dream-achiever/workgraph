# SPDX-License-Identifier: Apache-2.0
"""Cross-repo edge models (Phase 2)."""

from __future__ import annotations

from dataclasses import dataclass

EDGE_TYPE_SHARED_DEPENDENCY = "shared_dependency"
EDGE_TYPE_CONFIG_REFERENCE = "config_reference"
EDGE_TYPE_CONTRACT_MATCH = "contract_match"
EDGE_TYPE_CHANGE_COUPLING = "change_coupling"

# Pattern-matched OpenAPI x call-site edges (ADR-0023); below Phase 2 exact 1.0.
CONTRACT_MATCH_CONFIDENCE = 0.85

JOB_KIND_GRAPH_CORRELATE = "graph.correlate"


def correlate_coalesce_key(group_id: str) -> str:
    """One in-flight correlate job per group."""
    return f"graph-correlate:{group_id}"


@dataclass(frozen=True, slots=True)
class CrossRepoEdge:
    """Persisted cross-repo edge row."""

    id: str
    group_id: str
    edge_type: str
    src_repo_key: str
    src_ref: str
    dst_repo_key: str
    dst_ref: str
    confidence: float
    evidence: str
    computed_at: str
    generation: int = 0  # publish generation of the group's live snapshot (ADR-0032)


@dataclass(frozen=True, slots=True)
class DeclaredDependency:
    """One dependency coordinate declared in a manifest."""

    coordinate: str  # e.g. groupId:artifactId or npm name / PyPI / go module
    version: str
    manifest_path: str
    kind: str  # parent | dependency | bom-import | …


@dataclass(frozen=True, slots=True)
class ConfigHit:
    """One literal config token matching another member repo name."""

    src_repo_name: str
    dst_repo_name: str
    file_path: str  # relative to repo root
    line: int
    key: str
    raw_line: str
