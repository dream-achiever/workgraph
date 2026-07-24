# SPDX-License-Identifier: Apache-2.0
"""Cross-repo graph correlation (Phase 2+)."""

from __future__ import annotations

from workgraph.graph.config_refs import (
    datasource_identity_key,
    find_datasource_references,
)
from workgraph.graph.correlate import (
    CorrelateHandler,
    correlate_group,
    enqueue_correlate_for_repo,
    register_correlate_handler,
)
from workgraph.graph.models import (
    CONTRACT_MATCH_CONFIDENCE,
    DATASOURCE_KIND_KAFKA_TOPIC,
    DATASOURCE_KIND_MONGO_COLLECTION,
    EDGE_TYPE_CHANGE_COUPLING,
    EDGE_TYPE_CONFIG_REFERENCE,
    EDGE_TYPE_CONTRACT_MATCH,
    EDGE_TYPE_SHARED_DEPENDENCY,
    JOB_KIND_GRAPH_CORRELATE,
    CrossRepoEdge,
    Datasource,
    DatasourceHit,
    DatasourceReference,
    correlate_coalesce_key,
)
from workgraph.graph.store import CrossRepoEdgeStore, DatasourceStore

__all__ = [
    "CONTRACT_MATCH_CONFIDENCE",
    "DATASOURCE_KIND_KAFKA_TOPIC",
    "DATASOURCE_KIND_MONGO_COLLECTION",
    "EDGE_TYPE_CHANGE_COUPLING",
    "EDGE_TYPE_CONFIG_REFERENCE",
    "EDGE_TYPE_CONTRACT_MATCH",
    "EDGE_TYPE_SHARED_DEPENDENCY",
    "JOB_KIND_GRAPH_CORRELATE",
    "CorrelateHandler",
    "CrossRepoEdge",
    "CrossRepoEdgeStore",
    "Datasource",
    "DatasourceHit",
    "DatasourceReference",
    "DatasourceStore",
    "correlate_coalesce_key",
    "correlate_group",
    "datasource_identity_key",
    "enqueue_correlate_for_repo",
    "find_datasource_references",
    "register_correlate_handler",
]
