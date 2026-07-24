# Investigation 015 — Should a datasource hop factor into `workgraph_context` ranking?

| Field | Value |
|-------|-------|
| Status | Findings + a specific recommendation, **not yet implemented** — gated on review before any `mcp/ranking.py` / `mcp/context.py` change ships (unlike the mechanical propagation to `workgraph_coupled_repos` / CLI `graph blast-radius`, a ranking change touches every `workgraph_context` call, so it gets a review step) |
| Date | 2026-07-24 |
| Scope | The one open ADR-0032 Surface B follow-up: whether/how a `DatasourceHop` (Mongo/Kafka shared-identity coupling) should influence `workgraph_context`'s fan-out prune (`prune_member_paths`) and edge-aware ranking (`TYPE_WEIGHT`, `apply_edge_boosts`, `structural_edge_snippets`) |
| Related | [ADR-0032](../architecture/adr/0032-environment-aware-snapshot-and-datasource-blast-radius.md) (Surface B); [Investigation 014](investigation-014-environment-datasource-blast-radius-e2e.md) (fixture this one extends); [Investigation 013](investigation-013-datasource-identity-collision.md) (methodology precedent: resolve a design question with a real probe before any schema/code ships); Decision 026 (`TYPE_WEIGHT` / edge-aware ranking); `src/workgraph/mcp/context.py`, `src/workgraph/mcp/ranking.py`, `src/workgraph/mcp/merge.py` |
| Method | Real `build_context()` calls (not mocked at the ranking-function level) against an extended Investigation 014 fixture, with a per-repo fake CLI runner and a distinctive marker string, following Investigation 004's positive/negative-control methodology. Probe script ephemeral (`tempfile.mkdtemp`, not committed) — same convention as Investigation 013's own probe |
| Next free IDs at start | Investigation **015** (after 014); no new ADR number — this amends ADR-0032 in place, per Investigation 013's precedent, unless a reason to fork emerges (it didn't) |

## Why this needed a real probe, not a source read

The prior session's entry (`docs/BUILT.md`, `ADR-0032` Consequences) established *that* `build_context`'s ranking pipeline has no natural plug-in point for a `DatasourceHop` — `prune_member_paths`, `apply_edge_boosts`, `structural_edge_snippets`, and `edge_aligns` are all built around `CrossRepoEdge`'s shape (`confidence: float`, `edge_type: str` keyed into `TYPE_WEIGHT`, query-alignable `src_ref`/`dst_ref` text). That much was confirmed by reading the source. What it did **not** establish, and what turned out to matter most, is a fact about `prune_member_paths` itself that changes the shape of the whole question:

```python
def prune_member_paths(...) -> list[Path]:
    """Keep seed + 1-hop neighbors; full group if seed has no edges."""
    hops = hops_from_seed(edges, ...)
    if not hops:
        return list(member_paths)          # <- no restriction at all
    allowed_names = {seed_resolved.name} | {h.neighbor_name for h in hops}
    ...
```

**If the seed has zero `cross_repo_edges` of any type, prune does not restrict fan-out at all — it queries the whole group.** This means the "is a datasource-only-coupled repo invisible to `workgraph_context`" question does not have one answer; it has two, depending on whether the seed already participates in the edge graph for unrelated reasons. That distinction is exactly the kind of thing this repo's process requires proving with a real assertion rather than assuming from the ADR's framing — so the investigation tests both cases as separate scenarios.

## Fixture (extends Investigation 014, does not replace it)

Base: the same three-repo Investigation 014 shape — `binder-mtv`, `campaign-dps-mtv` (environment `MTV`), `campaign-dps-de` (environment `DE`) — all declaring the identical Mongo `campaigns` collection literal, `datasource_references` populated via the real scanner (not hand-inserted). Two scenarios branch from there:

| Scenario | Extra fixture step | Seed's `cross_repo_edges` |
|---|---|---|
| **A** — matches Investigation 014 exactly | none | **zero** (no `correlate_group` call touches `cross_repo_edges`, only the datasource scan runs) |
| **B** — extended | add a fourth repo `unrelated-svc` sharing a `pom.xml` dependency with `binder-mtv`; run real `correlate_group` | one real `shared_dependency` edge, `binder-mtv` ↔ `unrelated-svc` |

Query in both scenarios: a distinctive marker string (`campaigns_field_rename_probe_XYZ123`) that a fake per-repo CLI runner returns **only** for `campaign-dps-mtv`'s `codegraph explore` / `graphify query` calls; every other repo returns generic, unrelated text. This is Investigation 004's positive/negative-control shape: the marker can only appear in the final output if `campaign-dps-mtv` was both queried *and* survived merge.

Detection method, chosen deliberately: check for the `### campaign-dps-mtv` section header in `build_context`'s output, not a bare substring search for the marker — `format_merged` unconditionally echoes the query string in a `query='...'` header line regardless of whether any snippet matched, which would make a naive substring check pass vacuously. (Caught this on the first probe run — the corrected check is what the numbers below use.)

## Part 1.1 — Negative control: is `campaign-dps-mtv` actually omitted?

**Scenario A (seed has zero edges at all):**

```text
campaign-dps-mtv queried at all (fan-out)? True
### campaign-dps-mtv section present in final output? True
```

**Not omitted.** `prune_member_paths`'s "no hops → full group" fallback means every member gets queried regardless of any datasource coupling, and `merge_snippets`'s fairness floor (ADR-0030 / Investigation 011 H3: one best snippet per *queried* repo, and the first floor entry is never rejected for budget) means anything that got queried and produced non-empty output is virtually guaranteed a slot. In this scenario, the datasource hop was never the mechanism that made `campaign-dps-mtv` visible — the absence of *any* edge is.

**Scenario B (seed has one real edge, to an unrelated repo):**

```text
campaign-dps-mtv queried at all (fan-out)? False
### campaign-dps-mtv section present in final output? False
queried repos (from runner.calls): ['binder-mtv', 'unrelated-svc']
```

**Confirmed omitted.** `hops_from_seed` sees only the `binder-mtv` ↔ `unrelated-svc` edge; `prune_member_paths` restricts `query_paths` to `{binder-mtv, unrelated-svc}`; `campaign-dps-mtv` never gets a CLI call at all, real or fake. This is the omission ADR-0032's framing anticipated — but it only manifests once the seed has at least one other edge, which is the realistic case for almost any repo that participates in the correlate graph at all (Investigation 014's own fixture is deliberately minimal/isolated and doesn't hit it).

**Conclusion:** the omission is real, but conditional, not universal. It reproduces specifically when the seed is *already* graph-connected via some other `cross_repo_edges` row — which is the common case for a repo with real dependencies, not the edge case.

## Part 1.2 — Is this a realistic query shape, and is it a smaller problem here than for blast-radius/coupled-repos?

Two separable questions, both answered directly rather than assumed:

**Is the query shape realistic?** Reasonably so, and more so than a generic "is any Mongo query realistic" framing suggests: Investigation 014's own fixture shows the collection name (`campaigns`) is typically declared *literally* in both repos' config (`spring.data.mongodb.collection-name=campaigns`), and often echoed in class/DTO names in application code. A developer renaming a field would plausibly phrase a query mentioning the collection or a related term, which gives `edge_aligns`' token-overlap check something real to match against — not a contrived scenario.

**Is this a smaller problem for `workgraph_context` than for the other two tools?** **Yes, and the investigation should say so plainly rather than assume parity.** The reason is structural, not query-content-dependent:

- `workgraph_blast_radius` / `workgraph_coupled_repos` are **explicit** "what's coupled to X" questions. Any real coupling — including a datasource hop — is on-topic by construction, regardless of how the question is phrased. Omitting it there is an unconditional correctness bug (confirmed and fixed last session).
- `workgraph_context` is **free-text ranking**. Even after fixing the prune gap (Part 1.4), whether the datasource-coupled content gets *boosted* still depends on the query happening to align (lexically) with the datasource identity or the neighbor's actual code — a real but narrower surface than blast-radius's unconditional relevance. A query like "why is checkout failing" that happens to touch `binder-mtv` has no particular reason to surface `campaign-dps-mtv` even with a perfect ranking scheme, because nothing in the query concerns the shared Mongo collection at all.

So: the **prune omission** (Part 1.1 Scenario B) is the dominant, unconditional failure mode and is worth fixing outright. The **ranking weight** question is a real but secondary refinement whose payoff is narrower than it was for the other two tools.

## Part 1.3 — Candidate weights, tested empirically

Current `TYPE_WEIGHT` (`mcp/ranking.py`, `edge_strength = TYPE_WEIGHT[edge_type] * confidence`), confirmed from source:

| `edge_type` | `TYPE_WEIGHT` | Note |
|---|---|---|
| `config_reference` | 1.00 | exact-token match, deterministic |
| `contract_match` | 1.00 | but `CrossRepoEdge.confidence` is stamped `CONTRACT_MATCH_CONFIDENCE = 0.85` at write time (`graph/models.py`), so effective strength is `1.00 × 0.85 = 0.85` — the weight and the confidence are two different knobs, easy to conflate; kept them straight here |
| `shared_dependency` | 0.25 | weak/background signal |
| `change_coupling` | 0.40 | heuristic co-commit signal |

Method: rather than editing `TYPE_WEIGHT` in production code (out of scope this session), a synthetic `CrossRepoEdge` with `edge_type="datasource_hop"` was constructed in the probe and fed through the **real, unmodified** `hops_from_seed` / `apply_edge_boosts` / `structural_edge_snippets` functions, with `TYPE_WEIGHT["datasource_hop"]` monkeypatched to each candidate value for the duration of one probe run. This tests the actual mechanism, not a guess about it, while shipping no code.

Candidates tested: 0.25 (parity with `shared_dependency`), 0.40 (parity with `change_coupling`), 0.85 (parity with `contract_match`'s effective strength).

```text
prune_member_paths WITH synthetic datasource_hop present: ['binder-mtv', 'campaign-dps-mtv', 'unrelated-svc']
(any hop at all, regardless of weight, makes prune include the neighbor)

weight=0.25: structural_edge_snippet injected (query-aligned)=True, boosted score=1.250 (lexical alone=1.0)
weight=0.40: structural_edge_snippet injected (query-aligned)=True, boosted score=1.400 (lexical alone=1.0)
weight=0.85: structural_edge_snippet injected (query-aligned)=True, boosted score=1.850 (lexical alone=1.0)
```

Findings from this:

- **(a) whether `campaign-dps-mtv` now appears at all**: yes, for **any** of the three candidates, and — this is the important part — **for any weight value whatsoever**, including a hypothetical 0.0. `prune_member_paths`'s `allowed_names` set is built from `{h.neighbor_name for h in hops}`, with no reference to `h.strength` anywhere. **The prune fix and the weight choice are two independent decisions, not one.** A datasource hop just needs to register as *a* hop for the visibility problem (Part 1.1 Scenario B) to be solved; the weight only affects how prominently it's ranked once included.
- **(b) regression risk against the existing ranking test suite**: no assumptions in `tests/test_mcp_ranking.py` enumerate `TYPE_WEIGHT`'s exact key set (`grep -n "TYPE_WEIGHT" tests/*.py` — the two hits both reference specific existing keys by name, not `.keys()`/length), so adding a new key is structurally safe. The full suite (`tests/test_mcp_ranking.py`, `tests/test_mcp_context.py`) was re-run unchanged (no code was modified) as a baseline — 100% pass, as expected, since nothing in production code changed this session; this is a "the existing suite doesn't already assume something a future change would break" check, not a real regression test of a change that doesn't exist yet.
- **(c) `edge_aligns`' *structural-injection* path (used by `structural_edge_snippets`) is self-referential and not a useful weight signal**: it pools `align_tokenize(query) | align_tokenize(text)` where `text` is the edge's own auto-generated blurb (which embeds `src_ref`/`dst_ref` verbatim) — so the *distinctive* tokens (also derived from `src_ref`/`dst_ref`) trivially overlap the pool almost regardless of the user's actual query. This is true for real `cross_repo_edges` too, not a datasource-specific artifact — but it means "does the structural snippet get injected" is nearly independent of weight *and* largely independent of query content, for any 1-hop edge. The **boost** path (`edge_boost_for_snippet`, `require_text=True`) is the one that requires the candidate snippet's own text to align with the edge's ref tokens — that's the real, query-content-dependent signal, and it's where the weight value actually changes the final score.

## Part 1.4 — The fan-out-prune question, directly

Already answered empirically above, but stated as its own conclusion since the task asked for it directly: **a datasource-only neighbor should widen `prune_member_paths`, independent of any ranking-weight decision.** Evidence: Scenario B shows `campaign-dps-mtv` completely excluded from `query_paths` — not merely poorly ranked — whenever the seed has any other edge. There is no ranking fix that can compensate for a repo that was never queried in the first place; the omission has to be closed at the prune layer, not the scoring layer.

One risk explicitly checked and ruled out: **does widening prune reintroduce the fan-out cost problem Phase 5a was built to avoid?** Decision 026's whole point was bounding `query_paths` to seed + 1-hop neighbors instead of querying the entire group on every call. Widening prune to include datasource-only neighbors is still a **bounded, 1-hop** widening — it adds at most the (typically small) set of repos sharing a *specific* datasource identity, not the full group. It does not reopen the "query everyone every time" cost Decision 026 rejected; it's the same shape of bound, with one more edge type contributing to it. This is not a reason to hold back the prune fix.

## Part 2 — Recommendation (amends ADR-0032 Consequences — see that file for the canonical copy)

**Fix the prune gap. Ship the ranking weight too, using the existing `TYPE_WEIGHT × confidence` mechanism with no new formula — but with lower confidence in the exact number, stated honestly below.**

1. **`prune_member_paths` (`mcp/ranking.py`) gets a datasource-aware widening.** Concretely: `prune_member_paths` (or a thin wrapper `build_context` calls) should union `{h.neighbor_name for h in hops}` with the neighbor names from `datasource_hops_for_repo(...)` for the seed, when a `DatasourceStore` is available. **Recommended shape**: do **not** force `DatasourceHop` into `CrossRepoEdge`'s dataclass (it isn't one — it has no `id`/`group_id`/`generation`, and synthesizing those fields to satisfy the type would be a modeling lie that leaks into `edges_snapshot_line`'s generation-pinning honesty line). Instead, give `prune_member_paths` an additional optional parameter for datasource-neighbor names, kept as a parallel, explicitly-separate input — confident in this shape; the alternative (fake `CrossRepoEdge` rows) was tried in this investigation's probe purely as an experimental shortcut and should not be the shipped design.
2. **Ranking weight: `TYPE_WEIGHT["datasource_hop"] = 1.00`, with the `ENV-PAIRED` / `SHARED RESOURCE` distinction carried in `confidence`, not in the type weight** — `confidence=1.0` for `ENV-PAIRED`, `confidence=0.4` for `SHARED RESOURCE - different environment pairing` (matching `change_coupling`'s existing "real but heuristic/secondary" tier). This reuses the *exact* `edge_strength = TYPE_WEIGHT[type] × confidence` formula already in place — the same pattern `contract_match` (`TYPE_WEIGHT=1.00`, `confidence=0.85` at write time) already establishes for "one type weight, confidence carries the nuance." Effective strengths: `1.00` for `ENV-PAIRED` (same deterministic-evidence tier as `config_reference`/`contract_match` — a datasource hop is identity-key-matched, not fuzzy), `0.40` for `SHARED RESOURCE` (same tier as `change_coupling` — real, worth surfacing, but not the primary signal for this query). This directly answers the "two weights or one weight plus a non-ranking annotation" question from a menu of options: **one `TYPE_WEIGHT` entry, two `confidence` values** — not a bare annotation (it does affect ranking, appropriately) and not two separate `TYPE_WEIGHT` entries (unnecessary; the mechanism already has a knob for exactly this).
3. **Structural snippet injection** (`structural_edge_snippets`) should very likely apply to datasource hops too, using the same self-referential alignment behavior already established for real edges (Part 1.3c) — not a new mechanism, just extending the existing one to a second hop source.

### Confident about

- The prune fix is unconditionally correct and low-risk — it closes a real, empirically-confirmed, complete-omission bug, is bounded in scope the same way Decision 026's original design was, and doesn't require resolving the weight question first (the two are genuinely independent, per Part 1.3a).
- `TYPE_WEIGHT["datasource_hop"] = 1.00` (not a new bespoke tier) is the right home for the type weight itself, because the underlying evidence (`identity_key` match) is deterministic, the same class of evidence `config_reference`/`contract_match` already sit at 1.00 for.
- Reusing `confidence` (not a second dict) to carry the `ENV-PAIRED`/`SHARED RESOURCE` distinction is the right mechanism, because it's the exact precedent `contract_match` already set and requires zero new plumbing in `edge_strength`.

### Genuinely uncertain about

- **The exact `SHARED RESOURCE` confidence value (recommended 0.4).** `change_coupling`'s 0.40 was chosen as the nearest existing precedent for "real, secondary, heuristic-adjacent" signal, but a datasource hop's evidence is not actually heuristic (it's an exact `identity_key` match, same as the `ENV-PAIRED` case) — only its *practical relevance to this particular pairing* is weaker. `shared_dependency`'s 0.25 is an equally defensible anchor if the practical-relevance framing should dominate over the evidence-quality framing. This is a judgment call this investigation cannot fully resolve with a 3-repo fixture and no real multi-repo usage data — flagging it explicitly rather than picking one and presenting it as settled.
- **Whether the structural-injection self-referential behavior (Part 1.3c) is itself desirable** for datasource hops, or whether it should be tightened (e.g., require actual query alignment, not just self-referential ref-token overlap) as part of this change. This is a pre-existing property of `edge_aligns` for *all* edge types, not introduced by this work, but extending datasource hops into a path with a known (if long-standing) weak-alignment behavior deserves a second look rather than silent inheritance.

### Ruled out

- **Treating this as N/A, matching `workgraph_affected_tests`.** Ruled out because, unlike that tool, `build_context` genuinely can be improved here — the prune gap is real, not a "this tool structurally can't use this data" situation.
- **Fabricating `DatasourceHop` as a `CrossRepoEdge` row to reuse `hops_from_seed` unchanged.** Tried as a probe shortcut, works mechanically, but ruled out for the actual implementation: it would require synthesizing `id`/`group_id`/`generation` fields with no real meaning, and would make `edges_snapshot_line`'s "these are the edges this response's generation reflects" honesty line either wrong (if the fake rows are silently included) or require special-casing to exclude them (if not) — extra complexity for no benefit over a parallel, explicitly-separate input.
- **A wider prune (beyond the datasource-sharing repos specifically)** — never seriously considered; would reopen the exact "query everyone every time" cost Decision 026 rejected, for no evidentiary benefit the datasource-hop-specific widening doesn't already provide.
