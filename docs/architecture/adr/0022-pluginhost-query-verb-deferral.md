# ADR-0022: Defer PluginHost query verbs until Phase 5

- **Status:** Accepted
- **Date:** 2026-07-18
- **Related:** [VISION.md](https://github.com/dream-achiever/workgraph/blob/main/VISION.md) §8,
  [CROSS_REPO_ROADMAP.md](../CROSS_REPO_ROADMAP.md) Phases 1.5 & 5,
  [ARCHITECTURE.md](../ARCHITECTURE.md) §6.8,
  `src/workgraph/plugins/codegraph.py`, `src/workgraph/plugins/graphify.py`

## Context

VISION.md and the cross-repo roadmap want a provider-agnostic planner that
eventually calls CodeGraph/Graphify through a small shared verb set on
`PluginHost.invoke` (`query` / `explore` / `impact`, etc.).

As of this ADR, first-party hosts only implement lifecycle/sync operations.
Verified against source (not re-derived):

**`CodeGraphPlugin.invoke`** (`src/workgraph/plugins/codegraph.py`):

- Branches on `OP_HEALTH`, `OP_INIT_REPO`, `OP_SYNC_REPO` / `"sync"`.
- Every other operation string returns `unsupported operation: …`.

**`GraphifyPlugin.invoke`** (`src/workgraph/plugins/graphify.py`):

- Branches on `OP_HEALTH`, `OP_EXTRACT_REPO`, `OP_UPDATE_REPO`,
  `OP_SYNC_REPO` / `"sync"`.
- Every other operation string returns `unsupported operation: …`.

Nothing else is planned in this pass. The concrete query/explore/impact
shapes for Phase 1.5 are not known until real orchestrator queries exist.

## Decision

**Accepted — deliberate deferral, tracked:**

1. **Phase 1.5** calls the CodeGraph and Graphify **CLIs directly** (fan-out
   from `workgraph_context`), not through new `PluginHost` query verbs.
2. Do **not** invent a speculative shared verb set now.
3. **Revisit at the start of Phase 5** (mature the orchestrator): fold the
   proven CLI invocation shapes into provider-agnostic `PluginHost` verbs (or
   an equivalent port), so the planner stops branching on provider identity
   above the plugin layer.

This is not silent acceptance of a permanent gap.

## Resolution (2026-07-19)

**Superseded for query verbs by [ADR-0024](./0024-pluginhost-query-verbs.md).**
Phase 5b folded the proven CLI shapes into shared `PluginHost` verbs
(`query` / `explore` / `impact` / `callers`). Sync/lifecycle operations
described above remain unchanged.

## Consequences

- Phase 1.5 ships faster with less speculative API surface.
- ARCHITECTURE §6.8 “Gap (query planner)” remains open until Phase 5; the
  roadmap must cite this ADR so the revisit is not dropped.
- Sync/lifecycle via PluginHost is unchanged (`repo.sync` path stays as today).
