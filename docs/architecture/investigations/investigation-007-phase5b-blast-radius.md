# Investigation 007 — Phase 5b blast-radius + PluginHost verbs (Campaign)

| Field | Value |
|-------|-------|
| Status | Findings (Phase 5 closed) |
| Date | 2026-07-19 |
| Scope | Phase 5b: `workgraph_blast_radius`, `workgraph_coupled_repos`, ADR-0024 PluginHost verbs; fixture expanded to 5 members |
| Related | [Decision 026](../adr/legacy-026-edge-aware-ranking-fusion.md), [Investigation 006](investigation-006-phase5a-edge-aware-ranking.md), [ADR-0024](../adr/0024-pluginhost-query-verbs.md) |

## Fixture fix (step 1)

Added via Phase 1 CLI:

- `campaign-admin-be`
- `user_survey`

Then `workgraph graph deps --group campaign --refresh`.

| | Before | After |
|--|--------|-------|
| Members | 3 | **5** |
| Edges | 69 | **79** (shared 39 + config 34 + coupling 6) |

### Does this change 5a prune numbers on real data?

**Yes.** With 5 members, Decision 026 1-hop prune is no longer a no-op for every seed:

| Seed | Fan-out after prune |
|------|---------------------|
| `campaign-dps` | **5 → 5** (fully coupled to all siblings) |
| `binder` | **5 → 4** (drops `datasnack`) |
| `campaign-admin-be` | **5 → 4** (drops `datasnack`) |
| `user_survey` | **5 → 4** (drops `datasnack`) |
| `datasnack` | **5 → 2** (`datasnack` + `campaign-dps` only) |

Investigation 005’s query is seeded in `campaign-dps`, so that specific path still queries all five; the **speed claim vs Phase 1.5** is demonstrated on seeds like `datasnack` (2 CLIs worth of repos instead of 5) and on blast-radius (one in-repo `impact` + edge-store hops, no full-group explore fan-out).

## Provenance (Principle 7)

`workgraph_context` / blast / coupled responses now mark:

- `source=cli` — CodeGraph/Graphify PluginHost verb output
- `source=edge_store` — structural / hop evidence from `cross_repo_edges`

(Previously only the provider name `cross_repo_edge` distinguished them.)

## Validation query

```text
workgraph graph blast-radius campaign-dps:RecommendationApiFeignClient --group campaign
```

### In-repo (source=cli)

CodeGraph `impact` returns 8 affected nodes including
`RecommendationApiFeignClient`, `getDataSnackRecommendation`,
`FeignClientConfig.getRecommendationApiClient`, …
`as of 8645197` on campaign-dps.

### Cross-repo (source=edge_store)

Neighbors pulled in: **binder**, **campaign-admin-be**, **datasnack**,
**user_survey** — via `config_reference` (e.g. `supported.clients=binder`,
`DATASNACK_APOLLO_URL`) and `change_coupling` (Decision 025 rates ~0.47–0.73).

`workgraph_coupled_repos(campaign-dps)` lists the same edge-store couplings
with freshness on the seed only.

## ADR-0022 → ADR-0024

Query verbs `query` / `explore` / `impact` / `callers` implemented on
PluginHost; `workgraph_context` calls them via `mcp/provider_invoke.py`
(no planner-level argv branching).

## Verdict

Phase 5 exit met: an agent in campaign-dps, using only this MCP/CLI surface,
sees what breaks in-repo **and** which siblings are coupled — with
provenance and real 5-member prune numbers. Phase 6 not started.
