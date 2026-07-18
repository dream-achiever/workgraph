# SPDX-License-Identifier: Apache-2.0
"""Cross-repo graph correlation (Phase 2+)."""

from __future__ import annotations

from workgraph.graph.correlate import (
    CorrelateHandler,
    correlate_group,
    enqueue_correlate_for_repo,
    register_correlate_handler,
)
from workgraph.graph.models import (
    EDGE_TYPE_CONFIG_REFERENCE,
    EDGE_TYPE_SHARED_DEPENDENCY,
    JOB_KIND_GRAPH_CORRELATE,
    CrossRepoEdge,
    correlate_coalesce_key,
)
from workgraph.graph.store import CrossRepoEdgeStore

__all__ = [
    "EDGE_TYPE_CONFIG_REFERENCE",
    "EDGE_TYPE_SHARED_DEPENDENCY",
    "JOB_KIND_GRAPH_CORRELATE",
    "CorrelateHandler",
    "CrossRepoEdge",
    "CrossRepoEdgeStore",
    "correlate_coalesce_key",
    "correlate_group",
    "enqueue_correlate_for_repo",
    "register_correlate_handler",
]
