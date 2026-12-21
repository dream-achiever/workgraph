# Decision 026 — Edge-aware ranking fusion (Phase 5a)

| Field | Value |
|-------|-------|
| Status | Accepted |
| Date | 2026-07-19 |
| Kind | Implementation |
| Related | [VISION.md](https://github.com/dream-achiever/workgraph/blob/main/VISION.md) (frozen, Decision 024), [CROSS_REPO_ROADMAP.md](../CROSS_REPO_ROADMAP.md) Phase 5, [Investigation 005](../investigations/investigation-005-phase15-walking-skeleton.md), [Decision 025](legacy-025-change-coupling-scoring.md) |

## Context

Phase 1.5 `workgraph_context` ranks CLI snippets by pure lexical overlap.
Investigation 005 recorded two ranking-fixable misses on the Campaign
fixture:

1. **binder-first noise** — a binder `codegraph explore` block scored 1.00 on
   push/DTO token overlap, ahead of the real campaign-dps → binder / datasnack
   evidence.
2. **Missed `supported.clients=binder`** — Phase 2 already stores this as
   `config_reference`, but lexical merge never consumed `cross_repo_edges`, so
   the stream-config contract never appeared in the MCP response.

Phase 5a upgrades ranking and fan-out to use the same edge store. The
roadmap leaves the fusion formula unspecified. This decision fixes it before
wiring `merge.py` / `context.py`.

Out of scope (Phase 5b): `workgraph_blast_radius`, `workgraph_coupled_repos`,
ADR-0022 PluginHost verb folding.

## Decision

### 1. Boost **scales with edge confidence** (not a flat hop bonus)

Once an edge is present, its contribution is still graded by stored
`confidence`:

| Edge type | Typical confidence | Provenance |
|-----------|--------------------|------------|
| `config_reference` / `shared_dependency` | 1.0 | Exact token / GAV match (Phase 2) |
| `contract_match` | 0.85 | OpenAPI path × call-site (Phase 3 / ADR-0023) |
| `change_coupling` | ~0.44–0.71 on Campaign | Harmonic coverage rates (Decision 025) |

A flat “+1 if any hop exists” would let a weak `change_coupling` tie a
near-certain `config_reference`. Scaling preserves the store’s confidence
semantics in the ranker.

### 2. `edge_type` **does** matter — type weight × confidence

Exact-match / contract hops outweigh probabilistic coupling:

```
TYPE_WEIGHT = {
  config_reference:  1.00,   # near-certain config token
  contract_match:    1.00,   # near-certain path match (× 0.85 conf)
  shared_dependency: 0.25,   # package co-use; weak for call/config Qs
  change_coupling:   0.40,   # probabilistic; already lowest conf band
}

edge_strength(E) = TYPE_WEIGHT[E.edge_type] × E.confidence
```

Rationale vs Investigation 005: promoting Feign / `supported.clients` evidence
must beat binder DTO noise; shared Maven coords and release-train coupling
should still prune fan-out and give a modest boost, not dominate.

### 3. **Single-hop only** (no decayed 2-hop)

- Seed repo = member covering `active_file` (else cwd / `WORKGRAPH_GROUP`
  resolution already used by Phase 1.5).
- A hop is an undirected edge with one endpoint = seed.
- Fan-out set = `{seed} ∪ {other endpoint of each hop}`.
- Ranking boost uses the **same** hop set (no 2-hop paths).

Why not decayed 2-hop: Phase 5a’s prune goal is “query only coupled repos.”
A 2-hop path re-expands the campaign group toward full fan-out and belongs in
Phase 5b blast-radius traversal, not context merge.

Fallback: if the seed has **zero** edges, fan out to the full group (Phase 1.5
behavior) so an empty store does not silently shrink answers.

### 4. Fusion formula

```
lexical ∈ [0, 1]     # existing term overlap (unchanged)
edge_boost(snippet)  = max { edge_strength(E) · align(E, snippet, query)
                             : E is a 1-hop edge from seed that touches
                               snippet.repo }
                     = 0 if no such edge / no alignment

final_score = lexical + edge_boost   # uncapped; sort descending
```

`align` for **boost** requires distinctive `src_ref` / `dst_ref` / evidence
tokens to appear in the **snippet text** after stripping an exact query
echo (CodeGraph/Graphify often repeat the question in headers). Naming a
sibling in the question — or having the CLI echo `supported.clients` —
must not promote unrelated binder DTO noise. Structural edge injection
still matches query∪text so `supported.clients=binder` edges emit when the
question asks for them. Generic path tokens (`cable`, `stream`,
`configuration`, …) are stop-listed; boost alignment needs ≥2 meaningful
token hits (or one token of length ≥12). Merge sort breaks remaining score
ties by preferring `provider=cross_repo_edge` before other providers.

### 5. Structural edge snippets (fix miss #2)

Lexical CLIs often miss properties keys. For each 1-hop edge whose
`src_ref` / `dst_ref` / evidence tokens overlap the query, emit one
`provider="cross_repo_edge"` snippet citing `edge_type`, confidence,
endpoints, and refs. That is how `supported.clients=binder` surfaces even
when CodeGraph/Graphify never returned the properties file.

Cap: at most **12** structural snippets, preferring higher `edge_strength`,
deduped by `(edge_type, src_ref, dst_ref)`.

### 6. Freshness unchanged

Every response still lists `as of <sha>` / STALE **per repo actually
queried** after prune (ADR-0017 / Phase 1.5). No new MCP tool or response
shape fields.

## Consequences

- Investigation 005 miss #1: real edge-aligned campaign-dps (and structural
  binder config) snippets outrank binder DTO noise at lexical 1.00.
- Miss #2: `config_reference` structural snippets cite `supported.clients=binder`.
- Miss #3 (datasnack stub): still empty provider-side content — data problem,
  not fixed by ranking.
- Fan-out cost drops from `|group|` to `1 + degree(seed)` when edges exist.
- Phase 5b can add multi-hop blast-radius without revisiting this 1-hop
  fusion for `workgraph_context`.
