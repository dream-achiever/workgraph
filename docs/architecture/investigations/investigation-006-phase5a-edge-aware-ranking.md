# Investigation 006 — Phase 5a edge-aware ranking (Campaign fixture)

| Field | Value |
|-------|-------|
| Status | Findings (Phase 5a shipped against Decision 026) |
| Date | 2026-07-19 |
| Scope | Phase 5a of [CROSS_REPO_ROADMAP.md](../CROSS_REPO_ROADMAP.md): edge-aware fusion + pruned fan-out inside `workgraph_context` (no new MCP tools) |
| Baseline | [Investigation 005](investigation-005-phase15-walking-skeleton.md) |
| Related | [Decision 026](../adr/legacy-026-edge-aware-ranking-fusion.md) |
| Out of scope | `workgraph_blast_radius` / `workgraph_coupled_repos`, ADR-0022 PluginHost verb folding (Phase 5b) |

## Query (identical to Investigation 005)

> How does campaign-dps call datasnack and binder? Feign RecommendationApi supported.clients

`active_file` = `campaign-dps/.../FeignClientConfig.java`

Data dir: `~/Desktop/Campaign Project/.workgraph-data` (group `campaign`).

## Fixture note (group size)

Live `campaign` group at validation time has **3** members
(`campaign-dps`, `binder`, `datasnack`) — not yet the five-member set
(Decision 025 peers `campaign-admin-be` / `user_survey` were probed for
coupling scoring but not registered in this SQLite group). Unit tests cover
the **5 → 3** prune case with synthetic members; live numbers below use the
actual 3-member group.

## Fan-out before vs after

| | Repos queried | Members |
|--|---------------|---------|
| **Phase 1.5 (before)** | 3 | all group members (binder, campaign-dps, datasnack) |
| **Phase 5a (after)** | 3 | seed `campaign-dps` + 1-hop neighbors (same set — every member has ≥1 edge to dps) |

Prune is a no-op on this 3-member fixture because binder and datasnack are
both 1-hop from dps (`config_reference` / `shared_dependency`). Reduction is
real when uncoupled members exist: unit test
`test_build_context_prunes_cli_calls` registers five members with edges only
to binder+datasnack and asserts **9 CLI calls (3 repos × 3)** instead of 15,
and freshness lines omit `campaign-admin-be` / `user_survey`.

Edge store at run: 69 edges (`config_reference` 34 + `shared_dependency` 35);
69 undirected hops touch campaign-dps.

## Ranking before vs after

### Investigation 005 (lexical only)

1. **binder first** at score 1.00 — push/DTO `codegraph explore` noise.
2. **`supported.clients=binder` missing** from the response.
3. **datasnack empty** — stub repo (data problem).

### Phase 5a (Decision 026 fusion) — actual output head

```
workgraph_context group=campaign
query='How does campaign-dps call datasnack and binder? Feign RecommendationApi supported.clients'

## Freshness (ADR-0017 — commit-only sync)
binder as of c17c0e1 (STALE — HEAD is 7c7854e; graphify index behind HEAD)
campaign-dps as of 8645197 (indexes match HEAD)
datasnack as of dde6e49 (indexes match HEAD)

## Context (edge-aware lexical merge; no embeddings / no LLM)
### campaign-dps
[cross_repo_edge score=2.00]
config_reference confidence=1.00
campaign-dps → datasnack
src_ref=…/application.properties:…:DATASNACK_APOLLO_URL
…
[cross_repo_edge score=2.00]
config_reference confidence=1.00
campaign-dps → binder
src_ref=…/application-stream-prod.properties:…:cable.configuration.gdc_stream.supported.clients
dst_ref=binder
…
[codegraph score=2.00]
… RecommendationApiFeignClient …
### binder
[codegraph score=1.25]
… (explore / DTO noise still present, demoted) …
### datasnack
… thin / empty provider-side hits …
```

Repo section order: **campaign-dps → binder → datasnack** (was binder first).

| Check | Before (005) | After (5a) |
|-------|--------------|------------|
| First section | binder (noise) | **campaign-dps** (structural edges + Feign) |
| `supported.clients` | absent | **present** via `provider=cross_repo_edge` `config_reference` snippets |
| Freshness stamps | 3 × as-of/STALE | **unchanged** (still stamped per queried repo; binder STALE correct) |
| datasnack content | empty stub | **still empty** — data problem, not fixed by ranking |

## Verdict vs Phase 5a exit criteria

- Investigation 005 ranking-fixable misses **#1 and #2 resolved** on the real
  Campaign fixture (shown above, not only unit-asserted).
- Miss **#3 (datasnack stub)** remains a data gap; do not tune ranking for it.
- Fan-out prune logic shipped; live 3-member group is fully coupled to the
  seed so counts stay 3→3; synthetic 5-member test shows the reduction.

Full captured response: `/tmp/workgraph-phase5a-validation.txt` (session
artifact; not committed).
