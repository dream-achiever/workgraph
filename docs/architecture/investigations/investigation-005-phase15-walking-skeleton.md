# Investigation 005 — Phase 1.5 walking skeleton (Campaign fixture session)

| Field | Value |
|-------|-------|
| Status | Findings only (product path shipped; ranking gaps inform Phases 2–4) |
| Date | 2026-07-18 |
| Scope | Phase 1.5 of [CROSS_REPO_ROADMAP.md](../CROSS_REPO_ROADMAP.md): `workgraph_context` MCP against the Investigation 004 positive-control group (`campaign-dps`, `binder`, `datasnack`) |
| Out of scope | `cross_repo_edges`, correlation, embeddings, LLM ranking, PluginHost query verbs (ADR-0022) |

## Setup

- Repo group `campaign` registered under `~/Desktop/Campaign Project/.workgraph-data` with members:
  - `campaign-dps`, `binder`, `datasnack`
- MCP registration: `~/Desktop/Campaign Project/.cursor/mcp.json` exposes **only** the workgraph server (`workgraph mcp --config …`), not CodeGraph/Graphify per-repo MCP servers.
- Dependency: official Python MCP SDK (`mcp` / FastMCP), added to `pyproject.toml`.

## Query exercised

Same code path as the MCP tool (`build_context` / `workgraph_context`):

> How does campaign-dps call datasnack and binder? Feign RecommendationApi supported.clients

`active_file` = `campaign-dps/.../FeignClientConfig.java`

## What came back (usable)

### Freshness (required)

| Repo | Stamp | Note |
|------|-------|------|
| campaign-dps | `as of 8645197` | indexes match HEAD |
| datasnack | `as of dde6e49` | indexes match HEAD |
| binder | `as of c17c0e1` (**STALE**) | graphify index behind HEAD `7c7854e` — correctly surfaced, not silent |

### Hits that matched Investigation 004

- **campaign-dps → datasnack (Feign):** `RecommendationApiFeignClient` with `@RequestLine("POST /recommendation/datasnack")` and wiring via `FeignClientConfig` appeared in the campaign-dps section.
- Fan-out reached all three group members; response grouped by repo.

## What lexical-only ranking got wrong or missed

These gaps are exactly why Phases 2–4 exist — recorded here so they are not lost.

1. **Wrong-repo dominance (binder first).** Lexical scoring put a large **binder** `codegraph explore` block first (score 1.00) whose content was mostly push/notification processors and `CampaignDelivery` DTOs — intra-binder noise that matched query tokens like `campaign` / `binder` / explore echo, **not** the cross-repo stream client edge.
2. **Missed `supported.clients=binder`.** Investigation 004’s campaign-dps → binder contract signal (`cable.configuration.*_stream.supported.clients=binder` in stream properties) did **not** surface as first-class evidence. Lexical fan-out does not know that properties keys are coupling edges.
3. **datasnack provider side empty.** datasnack checkout is a genuine **stub** (~11 files, essentially `README.md`); indexes exist but are thin (CodeGraph DB ~140KB vs binder/dps ~42–46MB; Graphify ~21 nodes). Not an indexing failure — confirmed 2026-07-18 during Phase 2 prep. Consumer-side Feign evidence exists only in campaign-dps — Phase 3 provider matching still blocked (same caveat as Investigation 004).
4. **No edge-aware boost.** Without `cross_repo_edges`, the orchestrator cannot prefer Feign/route evidence over same-token binder noise, and cannot prune fan-out to coupled members only (Phase 5 goal).

## Follow-up (Phase 2)

Phase 2 `config_reference` edges now catch `supported.clients=binder` (and `DATASNACK_APOLLO_URL`…`/datasnack`) via structured config parsing — the miss in item 2 above is closed for correlation; MCP ranking still does not consume those edges until Phase 5.

## Follow-up (Phase 5a)

Resolved on the Campaign fixture — see [Investigation 006](investigation-006-phase5a-edge-aware-ranking.md) and [Decision 026](../adr/legacy-026-edge-aware-ranking-fusion.md): campaign-dps ranks first; `supported.clients` surfaces via structural `cross_repo_edge` snippets; datasnack stub emptiness unchanged.

## Verdict vs exit criterion

A real multi-repo question got a **usable** answer end-to-end using Phase 1 groups + existing per-repo CLIs only: freshness stamps present, Feign→datasnack evidence present, three-repo fan-out worked. Ranking quality is **not** evaluation-ready — Phases 2–4 should prioritize contract/manifest edges that would have promoted the Feign hit and demoted binder DTO noise, and eventually prune fan-out.

**Cursor UI note:** `.cursor/mcp.json` is registered in the Campaign Project workspace; the query above was executed through the same `workgraph_context` code path the MCP tool calls (stdio MCP was not separately driven from a second Cursor chat in this session).
