# Investigation 023 — `structural_edge_snippets` self-referential alignment injects irrelevant edges

| Field | Value |
|-------|-------|
| Status | **Confirmed; fixed as R22 (2026-07-28)** — Investigation 023's query-only alignment recommendation shipped (`edge_aligns(..., text="")`); initial structural snippet score now `lexical_score(query, text)` (secondary decision, same session). See RISKS.md R22. |
| Date | 2026-07-28 |
| Scope | `structural_edge_snippets` / `edge_aligns` (`src/workgraph/mcp/ranking.py`), reached via `build_context` |
| Related | Investigation 015 Part 1.3c (flagged self-referential structural injection as "worth a future look"); Investigation 021 (sibling `_edge_tokens` fallback leak on the *boost* path — fixed as R20); Decision 026 §4–§5 (stated intent: inject when refs overlap the **query**); R22 mitigation |
| Method | Same discipline as Investigation 021: re-read `structural_edge_snippets`/`edge_aligns` from source; built real, minimal fixtures via real `correlate_group()` calls (not hand-constructed `CrossRepoEdge`); ran unmocked `edge_aligns`/`structural_edge_snippets`; positive/negative/narrow-guard controls; then a full real `build_context()` call with a fake per-repo CLI runner |
| Next free ID at start | Investigation 023 |

## The question

Investigation 021 closed the *boost*-path leak (empty `_distinctive_ref_tokens` → `_edge_tokens` fallback). Investigation 015 had already noted, without a fixture proof, that the *structural-injection* path is self-referential: `structural_edge_snippets` builds `text` from the edge's own `src_ref`/`dst_ref`, then calls `edge_aligns(edge, query=query, text=text)` **without** `require_text=True`, so the alignment pool is `query ∪ text` where `text` was derived from the same refs that populate `distinctive`. Does that, in practice, inject a topically-irrelevant `cross_repo_edge` snippet into `workgraph_context` the way the deleted fallback used to boost unrelated CLI snippets?

## Step 1 — Source confirmation (exact call shape)

`structural_edge_snippets` (`ranking.py:346`) builds, for every 1-hop edge:

```text
{edge_type} confidence={confidence:.2f}
{src_name} → {dst_name}
src_ref={edge.src_ref}
dst_ref={edge.dst_ref}
```

then gates emission on `edge_aligns(edge, query=query, text=text)` — default `require_text=False`.

`edge_aligns` in that mode:

1. `distinctive = _meaningful(_distinctive_ref_tokens(edge))` (src_ref/dst_ref tokens, endpoint names stripped, `_ALIGN_STOP` applied).
2. If empty → `False` (R20; no `_edge_tokens` fallback anymore).
3. Else `pool = _meaningful(align_tokenize(query) | align_tokenize(text))`.
4. `hit = distinctive & pool`; align if any hit token has `len ≥ 12`, else if `len(hit) ≥ 2`.

Because `text` embeds `src_ref`/`dst_ref` verbatim, every non-stop distinctive token is **also** in `pool` via `text`, with **zero** dependence on the query. So any edge whose distinctive set already clears the `len(hit)≥2` / `len≥12` bar self-aligns. Stop-listing and the overlap guards do **not** break the self-loop for content-ful edges; they only shrink which edges have enough distinctive tokens to self-qualify.

This matches Decision 026 §5's *written* intent poorly: that section says emit when refs "overlap the **query**." §4's `query∪text` wording was meant to help query-matching edges emit; feeding the edge's own blurb back as `text` makes the union redundant with `distinctive` itself.

## Step 2 — Real fixture: content-ful edge + unrelated query → injects

Two real git repos (`campaign-dps`, `binder`), real group, real `correlate_group()` (not a hand-built edge). Seed property:

```properties
cable.configuration.ledger.supported.clients=binder
```

Produced edge:

```
src_ref = "application.properties:1:cable.configuration.ledger.supported.clients"
dst_ref = "binder"
```

Empirically:

```
_distinctive_ref_tokens (raw): application, cable, clients, configuration, ledger, properties, supported
_meaningful(distinctive):      clients, ledger, supported
```

Query: `"why does order processing sometimes fail"` — zero topical overlap with the edge.

```
pool from query alone: {does, fail, order, processing, sometimes, why}
hit from query alone:  {}
hit from text alone:   {clients, ledger, supported}   ← entire distinctive set
edge_aligns(...) = True
structural_edge_snippets(...) → 1 snippet (injected)
```

Boost path on an unrelated OrderDTO snippet (`require_text=True`) correctly returns `False` — this leak is **structural-injection-only**, not a reopening of R20.

## Step 3 — Guards that still work (Investigation 021-shaped narrow misses)

| Fixture | Distinctive after `_meaningful` | Injects on unrelated query? |
|---------|----------------------------------|-----------------------------|
| `application.config=binder` (generic; R20 fixture) | `{}` | **No** — empty distinctive → `False` (R20 fix holds) |
| `application.ledger=binder` (one short distinctive token) | `{ledger}` (len 6) | **No** — `len(hit)=1` and `<12` blocked by the existing guard |
| `application.recommendationapi=binder` (one long distinctive token) | `{recommendationapi}` (len 17) | **Yes** — single `len≥12` hit self-aligns |

Same shape as Investigation 021 Steps 2–3: the `len(hit)≥2` guard blocks the weakest case; the realistic content-ful case (and the single long-token case) still fails.

## Step 4 — Full `build_context()` impact + negative control

Same Investigation 021 Step 4 pattern: real `correlate_group` edge, real ranking, only CodeGraph/Graphify subprocesses faked.

**Positive (content-ful edge, unrelated query):**

```
### campaign-dps
[cross_repo_edge source=edge_store score=2.00]
config_reference confidence=1.00
campaign-dps → binder
src_ref=application.properties:1:cable.configuration.ledger.supported.clients
dst_ref=binder
```

The irrelevant edge summary is the **top-ranked** item in the seed's section. Score `2.00` is a second, compounding artifact of the same self-loop: the injected snippet is created with `score=hop.strength` (1.0), then `apply_edge_boosts` does `lexical = max(s.score, lexical_score(...))` (keeps 1.0) and `edge_boost_for_snippet(..., require_text=True)` against that same self-derived blurb (also 1.0) → `final = 1.0 + 1.0`. Primary bug is the injection; the double-count is a downstream amplifier once injection has already happened.

**Negative control (generic `application.config=binder`, same unrelated query):** no `cross_repo_edge` snippet in the merged body — only CLI noise at ≤0.33. Isolates the cause to non-empty-distinctive self-alignment, not "any 1-hop edge always injects."

**Narrow control (`application.ledger=binder`):** also no structural snippet — confirms the `len(hit)≥2` guard still saves the single-short-token case end-to-end.

## Concrete recommendation (not a menu)

Make structural-injection alignment depend on the **query**, not on the edge's own summary blurb — bringing the implementation in line with Decision 026 §5's stated rule ("overlap the query").

Concretely, in `structural_edge_snippets`, stop passing the self-derived `text` into `edge_aligns`'s alignment pool. Minimal change that preserves the existing function:

```python
# Keep building `text` for the Snippet body exactly as today.
# Align against the query only:
if not edge_aligns(edge, query=query, text=""):
    continue
```

With `text=""`, the non-`require_text` branch becomes `pool = _meaningful(align_tokenize(query))`, so `hit = distinctive ∩ query_tokens`. An unrelated query no longer self-satisfies; a query that actually mentions `supported`/`clients`/`ledger` (or one long distinctive token from the ref) still injects — which is exactly the Phase 1.5 / Decision 026 miss this path was built to fix.

Optionally (same session or immediate follow-up): when emitting structural snippets, set the initial `Snippet.score` to `0.0` (or to `lexical_score(query, text)` only) before `apply_edge_boosts`, so a legitimately query-aligned injection is not auto-double-counted to `2× strength` via `max(s.score, lexical) + boost` against its own blurb. That is secondary to the gate fix and can be decided in review; the gate fix alone already removes the irrelevant-injection failure class.

**Not recommended, and why (ruled out, not left ambiguous):**

- **Raising `len(hit)` from 2 to 3** — the content-ful Campaign-shaped edge already has three distinctive tokens (`clients`/`ledger`/`supported`); a higher threshold just relocates the same self-loop.
- **Dropping structural injection entirely** — Decision 026 §5 / Investigation 005 miss #2 (`supported.clients` never surfaced via CLI lexical merge) is still a real problem; the path should require query overlap, not disappear.
- **Switching structural to `require_text=True` against the blurb** — that is the same self-loop under a different flag; it does not introduce a query dependency.
- **Re-opening R20 / restoring any `_edge_tokens`-like fallback** — orthogonal; empty-distinctive edges correctly stay out.

**What this means for callers if adopted:** a content-ful `config_reference` (or any edge with ≥2 distinctive tokens / one ≥12-char token) would only appear as a `cross_repo_edge` snippet when the user's query actually shares distinctive ref tokens with it. Edges remain fully visible in `workgraph_blast_radius` / `workgraph_coupled_repos` / `graph deps` (those do not call `edge_aligns`). The boost path (`require_text=True` against CLI snippet text) is unchanged.

## Explicit non-actions (at investigation time)

- No change to `src/workgraph/mcp/ranking.py` in the investigation session — fix was an explicitly gated follow-up pending review (Investigation 015 / ADR-0032 precedent on this exact question; Investigation 021's identical deferral before R20).
- No new committed test in the investigation session — throwaway scratch probes only, matching Investigation 013/015/021.

**Follow-up (2026-07-28):** R22 shipped the query-only gate + `lexical_score` initial score; regression tests in `tests/test_mcp_ranking.py`.

## Hit / miss

| Check | Result |
|-------|--------|
| Confirmed from source: structural path passes self-derived `text` into non-`require_text` `edge_aligns` | **Hit** |
| Real `correlate_group()` content-ful edge with non-empty distinctive tokens | **Hit** — `supported.clients` fixture |
| Unrelated query still injects the edge's own summary as a snippet | **Hit** — `structural_edge_snippets` returns 1 |
| `len(hit)≥2` / stop-list block *all* self-alignment in practice | **Miss as a complete mitigation** — blocks empty-distinctive and single-short-token cases only |
| Single long token (`len≥12`) also self-injects | **Hit** — `recommendationapi` |
| Negative control (generic / empty distinctive) does not inject | **Hit** — R20 still holds |
| Reproduced in real `build_context()` output (`cross_repo_edge` top of section, score=2.00) | **Hit** |
| Concrete recommendation given (not a menu) | **Hit** — query-only alignment pool for structural injection |
