# ADR-0024: PluginHost query verbs (Phase 5b)

- **Status:** Accepted
- **Date:** 2026-07-19
- **Supersedes (partial):** [ADR-0022](./0022-pluginhost-query-verb-deferral.md)
  — the *deferral* of query verbs; sync/lifecycle ops unchanged
- **Related:** [CROSS_REPO_ROADMAP.md](../CROSS_REPO_ROADMAP.md) Phase 5b,
  [VISION.md](https://github.com/dream-achiever/workgraph/blob/main/VISION.md) §8 / Principle 7,
  `src/workgraph/plugins/verbs.py`,
  `src/workgraph/plugins/codegraph.py`,
  `src/workgraph/plugins/graphify.py`,
  `src/workgraph/mcp/provider_invoke.py`,
  [Investigation 037](../investigations/investigation-037-codeowners-ownership-annotation-design.md)
  (`source=local_file` amendment), `src/workgraph/graph/codeowners.py`

## Context

ADR-0022 deferred provider-agnostic `PluginHost` query verbs until Phase 5,
when real CLI shapes from the orchestrator were known. Phase 1.5–4 proved:

| Verb | CodeGraph CLI | Graphify CLI |
|------|---------------|--------------|
| `query` | `codegraph query -p … [-j] [-l N] <q>` | `graphify query <q> --budget N [--graph …]` |
| `explore` | `codegraph explore -p … --max-files N <q>` | unsupported |
| `impact` | `codegraph impact -p … [-j] [-d N] <symbol>` | unsupported |
| `callers` | `codegraph callers -p … [-j] [-l N] <symbol>` | unsupported |

Phase 1.5 `workgraph_context` branched on provider identity above the plugin
layer (direct argv construction). Phase 5b closes that gap.

## Decision

1. Shared operation strings live in `workgraph.plugins.verbs`
   (`OP_QUERY`, `OP_EXPLORE`, `OP_IMPACT`, `OP_CALLERS`).
2. `CodeGraphPlugin.invoke` / `GraphifyPlugin.invoke` implement those verbs
   (Graphify: `query` only; others return `unsupported operation`).
3. MCP orchestration (`workgraph_context`, blast-radius) calls
   `PluginManager.invoke(provider, verb, payload)` via
   `mcp/provider_invoke.py` — no argv branching in the planner.
4. Payload fields (provider-agnostic): `path`, `query` / `symbol`,
   `json`, `limit`, `max_files`, `depth`, `budget`, `timeout_seconds`.
5. Response provenance (Principle 7): CLI results marked `source=cli`;
   `cross_repo_edges` injections marked `source=edge_store`; the
   `workgraph_blast_radius`/`workgraph_coupled_repos` `## Ownership` section
   (Investigation 037 — repo-level CODEOWNERS default-owner annotation,
   `graph/codeowners.py`) marked `source=local_file`. A local file read is
   neither a plugin invocation nor an edge-store fact, so it gets a third
   provenance value rather than being folded into either existing one.

## Consequences

- ADR-0022’s deliberate deferral is **resolved** for query verbs; its
  Phase 1.5 CLI-direct path is historical.
- ARCHITECTURE §6.8 “Gap (query planner)” closes for the proven verb set.
- Adding a third provider means implementing the same verb names, not new
  planner branches.
- Sync/lifecycle ops (`sync_repo`, `health`, …) unchanged from ADR-0022 era.
