# SPDX-License-Identifier: Apache-2.0
"""Provider-agnostic PluginHost query verb names (ADR-0024 / Phase 5b).

Proven CLI shapes from Phase 1.5-4 folded into shared operation strings so
callers (``workgraph_context``, blast-radius) invoke ``PluginManager.invoke``
without branching on provider identity above the plugin layer.
"""

from __future__ import annotations

# Shared verbs (both providers accept the name; unsupported → PluginResult error).
OP_QUERY = "query"
OP_EXPLORE = "explore"
OP_IMPACT = "impact"
OP_CALLERS = "callers"
