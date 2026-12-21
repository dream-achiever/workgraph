# Investigation 021 — `edge_aligns`' `_edge_tokens` fallback spuriously boosts unrelated snippets

| Field | Value |
|-------|-------|
| Status | **Investigation only, confirmed — no fix applied** (per this session's brief; ADR-0032's own note says this needs review first) |
| Date | 2026-07-26 |
| Scope | `edge_aligns` / `_edge_tokens` / `_distinctive_ref_tokens` (`src/workgraph/mcp/ranking.py`), reached via `edge_boost_for_snippet` → `apply_edge_boosts` → `build_context` |
| Related | Investigation 015 ("`edge_aligns`' self-referential structural-injection left untouched... flagged as worth a future look, not fixed this session"); Investigation 005 ("Evidence JSON... schema keys... leak into unrelated snippets") |
| Method | Same discipline as Investigation 013/015: built a real, minimal fixture via a real `correlate_group()` call (not a hand-constructed `CrossRepoEdge`); confirmed `_distinctive_ref_tokens` is empty for it; ran the real (unmocked) `edge_aligns`/`edge_boost_for_snippet` functions; positive/negative-control comparison against a content-ful edge; then a full real `build_context()` call with a fake per-repo CLI runner (the established Investigation 014/015 pattern) to see the effect on actual merged, ranked output |
| Next free ID at start | Investigation 021 |

## The question

`edge_aligns` (`ranking.py:293`) computes `distinctive = _meaningful(_distinctive_ref_tokens(edge))`, which **deliberately excludes** the edge's own endpoint repo names — the docstring is explicit: *"Bare name overlap (query says 'binder') must not boost unrelated binder DTO noise."* But when that computation is empty, it falls back to `distinctive = _meaningful(_edge_tokens(edge))`, which does **not** exclude endpoint names, and additionally tokenizes `edge.evidence` (raw JSON) — something `_distinctive_ref_tokens`'s own docstring says must be excluded (*"Evidence JSON is ignored here — its schema keys ... are too generic and leak into unrelated snippets (Investigation 005)"*). The question: does this fallback, in practice, reintroduce the exact class of noise the primary function exists to prevent?

## Step 1 — A real, minimal fixture with empty `_distinctive_ref_tokens`

Two real git repos, `campaign-dps` (seed) and `binder`, in a real group, correlated via a real `correlate_group()` call (not a hand-built edge). `campaign-dps/application.properties` contains one line:

```properties
application.config=binder
```

This produces one real `config_reference` edge:

```
src_ref = "application.properties:1:application.config"
dst_ref = "binder"
```

Both `application` and `properties` and `config` are in `_ALIGN_STOP`; `binder` (the `dst_ref`) is excluded outright as an endpoint name. Confirmed empirically:

```
_distinctive_ref_tokens (primary): set()
_edge_tokens (fallback pool):       {'campaign', 'reference', 'repo', 'binder', 'dst', 'text'}
```

The fallback pool contains `binder` (the excluded endpoint name, as expected) **and** `repo`/`dst`/`text`/`reference` — generic tokens leaking in from `edge.evidence`'s JSON structure (`src_repo`/`dst_repo` keys) and `edge_type` (`config_reference` → `reference`), exactly the category Investigation 005 already flagged.

This is a realistic, not contrived, shape: any `config_reference` hit on a generic property name (`application.config`, `spring.config.import`, or similar) in a root-level `application.properties`/`.yml` — extremely common Spring Boot conventions — produces exactly this empty-distinctive edge.

## Step 2 — First attempt: single bare-name overlap did *not* align (a real guard already exists)

Naive expectation: any snippet in `binder` mentioning the word "binder" (e.g. `package com.binder.dto;`) would spuriously align via the fallback. Tested directly against the real `edge_boost_for_snippet` (unmocked): **boost = 0.0**. `edge_aligns` requires `len(hit) >= 2` (or one token ≥12 chars) — a single overlapping token (`binder` alone) is not enough. This guard works as designed and is worth noting as a genuine mitigation, not a gap.

## Step 3 — Two incidental overlaps *did* align (the real leak)

Extended the snippet with one more word that's *also* in the fallback pool's evidence-JSON leakage — a plausible code comment, not a contrived string:

```java
package com.binder.dto;

// legacy repo reference cache, do not use for new code
public class OrderDTO {
    private String orderId;
}
```

Query: `"why does order processing sometimes fail"` — no lexical relationship to this snippet or to `binder`/`repo`/`reference` at all.

```
overlap: {'repo', 'reference', 'binder'}
edge_boost_for_snippet(...) = 1.0
```

Three overlapping tokens clears the `len(hit) >= 2` bar → **maximum boost (1.0)**, purely from the fallback's endpoint-name + evidence-schema leakage, for a snippet and query that share **zero** real topical content.

**Negative control** (same snippet, same query, but the *content-ful* edge from `cable.configuration.ledger.supported.clients=binder` instead of the trivial one — real distinctive tokens `{'supported', 'ledger', 'clients'}`, no fallback triggered): **boost = 0.0**. Confirms the leak is specifically attributable to the fallback, not to some other mechanism — under normal (non-empty-distinctive) operation, the exact same unrelated snippet correctly gets nothing.

## Step 4 — Confirmed in a real `build_context()` call, not just the isolated function

Same fixture, run through the actual MCP context-assembly pipeline (`build_context`) with a fake per-repo CLI runner (Investigation 014/015's established pattern — real `correlate_group`, real ranking code, only the CodeGraph/Graphify subprocess boundary is faked):

```
### binder
[codegraph source=cli score=1.00]
package com.binder.dto;

// legacy repo reference cache, do not use for new code
public class OrderDTO {
    private String orderId;
}

[graphify source=cli score=0.33 also_matched_in=campaign-dps]
seed repo has nothing about order processing either

[codegraph source=cli score=0.00 also_matched_in=campaign-dps]
- class X @ X.java:1 score=1.0
```

The irrelevant `OrderDTO` snippet is the **top-ranked** item in `binder`'s section (`score=1.00`, driven entirely by `lexical(0.0) + edge_boost(1.0)` — there is no lexical relationship between the query and this snippet at all) — ahead of every other candidate. This is a real, measurable ranking distortion in the actual tool output a user would see from `workgraph_context`, not a theoretical concern.

## Concrete recommendation (not a menu)

Remove the `_edge_tokens` fallback; let `edge_aligns` return `False` when `_distinctive_ref_tokens` is empty (the existing `if not distinctive: return False` guard at line 313–314 already handles this — it would simply trigger more often, for exactly the trivial/generic-ref edges demonstrated here). Concretely:

```python
distinctive = _meaningful(_distinctive_ref_tokens(edge))
if not distinctive:
    return False
```

Rationale for recommending removal over "narrow the fallback" (e.g. exclude `evidence` from `_edge_tokens` too, or raise the overlap threshold): an edge whose *only* real distinguishing content is a generic property key and a bare repo name genuinely has nothing edge-specific to say about whether it should structurally inject into or boost a particular snippet — that is precisely the situation `_distinctive_ref_tokens` was built to detect and exclude. Falling back to a different, noisier token source for exactly that case inverts the intent rather than degrading gracefully. This also does not require inventing new filtering logic — it deletes code rather than adding it.

**Not recommended, and why (ruled out, not left ambiguous)**: narrowing `_edge_tokens` (e.g. dropping `evidence`) still leaves the endpoint-bare-name reintroduction (`binder` alone almost cleared the bar with just one more coincidental word); raising the overlap threshold from 2 to 3 only shifts where the same class of failure reappears (a 3-word coincidental overlap is still findable, as this investigation's own Step 3 fixture shows) rather than addressing the structural cause.

**What this means for callers if adopted**: an edge like the `application.config=binder` fixture would simply never be structurally injected or used to boost a snippet — it would still exist in `cross_repo_edges` and in `workgraph_blast_radius`/`workgraph_coupled_repos` output (those don't call `edge_aligns`), only `workgraph_context`'s snippet-level structural injection/boost path is affected.

## Explicit non-actions (per this session's brief)

- No change to `src/workgraph/mcp/ranking.py` — investigation only, per the explicit instruction and ADR-0032's own "needs review first" note.
- No new committed test — the probe scripts used for this investigation are throwaway (scratch directory), matching Investigation 013/015's own precedent of ad hoc, uncommitted probes for open design questions.

## Hit / miss

| Check | Result |
|-------|--------|
| Real, minimal fixture with empty `_distinctive_ref_tokens` (not reasoned about abstractly) | **Hit** — `application.config=binder` in `application.properties`, produced by a real `correlate_group()` call |
| Single bare-name overlap alone spuriously aligns | **Miss** — the `len(hit) >= 2` guard genuinely blocks this |
| Two-token incidental overlap (endpoint name + evidence-schema leakage) spuriously aligns | **Hit** — `boost = 1.0` for a fully unrelated snippet/query pair |
| Negative control (content-ful edge, same snippet/query) confirms fallback is the specific cause | **Hit** — `boost = 0.0` |
| Reproduced in a real `build_context()` call, not just the isolated function | **Hit** — irrelevant snippet ranked top (`score=1.00`) in the merged output |
| Concrete recommendation given (not a menu) | **Hit** — remove the fallback; rejected alternatives stated with reasons |
