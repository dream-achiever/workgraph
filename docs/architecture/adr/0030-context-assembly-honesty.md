# ADR-0030: Context-assembly honesty (Investigation 011)

- **Status:** Accepted
- **Date:** 2026-07-23
- **Related:** [Investigation 011](../investigations/investigation-011-context-assembly-correctness.md),
  [Investigation 031](../investigations/investigation-031-phase-12-search-design.md),
  [Investigation 032](../investigations/investigation-032-phase-12-grep-elimination-implementation.md),
  [VISION.md](https://github.com/dream-achiever/workgraph/blob/main/VISION.md) Principle 7,
  [ADR-0025](./0025-branch-commit-dimension-honesty.md),
  [ADR-0027](./0027-impact-intelligence-affected-tests-services.md),
  Decision 026 edge-aware merge,
  Phase 12 close-out (`workgraph_files`)

## Context

Investigation 011 reproduced five context-assembly gaps (re-verified H4 Setup B
in this implementation session: pruned `stale-lone` still has no STALE line in
`workgraph_context` while `probe_freshness` marks it STALE and `member HEADs`
still lists its current SHA):

| # | Gap |
|---|-----|
| H1 | `merge_snippets` drops for `char_budget`; `format_merged` is silent |
| H2 | Global text-fingerprint dedup drops another repo’s identical hit with no note |
| H3 | Equal-score greedy fill ties on `repo` name → late alphabet loses coverage |
| H4 | Freshness probed only for pruned `query_paths` → stale non-neighbors vanish |
| H5 | Blast / affected-tests stamp STALE but still dump live-looking impact JSON |

All five violate Principle 7 if a Cursor agent treats the response as complete
and current. Two decision surfaces.

### Surface A — merge / truncate fairness (H1–H3)

**H1 — budget signal**

| Option | Shape | Cost |
|--------|-------|------|
| **A1 — Bare count** | e.g. `3 snippets omitted for budget` | Cheap; caller still cannot see *which* repos lost coverage |
| **A2 — Per-repo breakdown** | e.g. `3 snippets omitted for budget: beta-svc(-1), gamma-svc(-1)` | Slightly longer banner; explains the incomplete picture |

**H2 — cross-repo dedup**

| Option | Shape | Cost |
|--------|-------|------|
| **A3 — Repo-scoped key** | Keep both copies (no collision) | Honest; burns scarce budget on near-duplicate text |
| **A4 — Global dedup + annotate** | Keep one survivor; header `also_matched_in=<repos>` | Saves budget; still discloses the other match (Principle 7) |

**H3 — tie-break / fill**

| Option | Shape | Cost |
|--------|-------|------|
| **A5 — Drop repo-name from sort only** | Sort `(-score, provider_rank)` then arbitrary stable id | Removes alpha bias; under tight budget one high-score repo can still monopolize all slots |
| **A6 — Fairness floor then greedy** | Reserve best snippet per qualifying repo first (ordered by score, then stable non-name tie); then fill remaining budget by score across leftovers | Slightly more code; score still dominates after every repo has a chance at representation |

### Surface B — staleness vs prune / symbol lookup (H4–H5)

**H4 — freshness scope**

| Option | Shape | Cost |
|--------|-------|------|
| **B1 — Status quo (query_paths only)** | Cheap; conflates relevance prune with trust |
| **B2 — Full membership pre-prune** | Probe / stamp every group member; fan-out prune still controls snippets only | Extra `probe_freshness` calls per context; caller can trust STALE independently of relevance |

**H5 — stale blast / affected-tests**

| Option | Shape | Cost |
|--------|-------|------|
| **B3 — Hard gate** | Refuse / error when seed is STALE | Safest; hides still-useful edge hops and forces a sync before any answer |
| **B4 — Warn-loud** | Still return CLI impact + edges, but prefix an unmissable `STALE WARNING` that the symbol may not exist at HEAD | Agent can still read structure; wrong test tips waste time but do not mutate the tree (ADR-0027 does not run tests) |

## Decision

### Surface A

1. **H1 — choose A2** — When any snippet is omitted for budget, `format_merged`
   emits a per-repo omission line (count + `repo(-n)` breakdown). Silent
   truncation is forbidden.

2. **H2 — choose A4** — Keep global fingerprint dedup (budget-aware). The
   surviving snippet’s header lists `also_matched_in=<other repos>` when
   another repo collided. Prefer annotation over duplicate full text (weighs
   with H1’s scarce budget).

3. **H3 — choose A6** — Fairness-aware fill: (1) one best snippet per repo that
   still fits, ordered by `(-score, provider_rank, first_seen)` — **not**
   `repo` name; (2) remaining budget filled greedily by the same key among
   leftovers. Score still wins once every repo has had a floor chance.

### Surface B

4. **H4 — choose B2** — Compute and report freshness for **all** group members
   before / independent of Decision 026 fan-out prune. Prune remains a
   relevance decision; STALE remains a trust decision.

5. **H5 — choose B4** — Warn-loud, not hard-gate. `workgraph_blast_radius` and
   `workgraph_affected_tests` keep returning provider output and edge hops, but
   when the seed repo is STALE they prepend an unmissable warning that the
   symbol may not exist at current HEAD and that the body is from a lagging
   index. Rationale: ADR-0027 recommendations do not execute tests — a wrong
   tip costs developer time, not repo corruption; hard-gating would also hide
   still-valid `source=edge_store` hops. Hard-gate remains available as a
   future opt-in if dogfood shows agents ignore the warning.

### Surface C — non-Snippet provenance (Phase 12 / Investigation 031–032)

6. **Exhaustive search is not a `Snippet` channel.** `workgraph_search`
   returns line-numbered matches, never funneled through `merge_snippets`.
   Its response banner carries `source=local_scan` (in-process,
   repo-root-bounded filesystem scan). This sits alongside `source=cli`
   (provider CLI) and `source=edge_store` (derived edges) on the Principle 7
   provenance axis — a third label for a different tool shape, not a new
   `Snippet.provider` value.

   **Amendment (Phase 12 close-out) — `workgraph_files` is a second
   `source=local_scan` surface.** `workgraph_files(file_glob, active_file,
   repos, max_matches_per_repo)` (`mcp/files.py`) is the file-listing
   complement to `workgraph_search`'s content scan: path/glob comparison
   only, no file content read for matching. It reuses `search.py`'s
   `iter_searchable_files` walker unchanged (same `_SKIP_DIR_NAMES`
   bounding, binary-probe/size-gate, `git check-ignore`) and the same
   timeout-sliced `ThreadPoolExecutor` fan-out (factored into
   `mcp/_fanout.py` so both tools share one engine). Response banner and
   omitted-cap honesty follow `workgraph_search`'s exact shape:
   `source=local_scan`, `# omitted: N matches` per repo on cap,
   `timed_out` per repo on the overall wall-clock deadline. Not a new
   provenance label — the same `local_scan` surface, a second tool.

   Phase 11’s `source=local_file` (docs corpus → `Snippet` headers) has now
   shipped: `Snippet.provider="docs"` renders header `source=local_file` in
   `_format_snippet_header`, fed by `_snippets_from_local_docs` in
   `build_context`’s per-`query_paths` loop (`mcp/context.py`), scanning the
   default globs as designed (`docs/architecture/adr/**/*.md`,
   `docs/decisions/**/*.md`, `docs/architecture/**/*.md`; Markdown only,
   path-deduped, whole-file with the existing 8,000-char truncate). It
   remains a `Snippet`-header label distinct from `local_scan`.

## Consequences

- `merge_snippets` returns a `MergeResult` (snippets + per-repo budget
  omissions); `Snippet` may carry `also_matched` repos; `format_merged`
  renders both signals.
- `build_context` probes every member path for freshness lines.
- `_format_blast` / `build_affected_tests` emit the ADR-0030 stale warning
  block when seed `RepoFreshness.stale` is true.
- `workgraph_search` banners use `source=local_scan` (Phase 12); omitted-cap
  honesty uses `# omitted: N matches` per repo (same Principle 7 class as
  budget omission banners). `build_context` docs snippets (`provider="docs"`,
  Phase 11) use the related but distinct `source=local_file` label.
- ROADMAP: hardening note alongside Phase 7 / 1.5–5a merge (same pattern as
  ADR-0029), not a new phase; Phase 12 search amends this ADR in place.
- Regressions: `tests/test_context_assembly_honesty.py` mirrors Investigation
  011’s adversarial cases 1:1; `tests/test_mcp_search.py` covers search
  provenance and omitted-cap honesty.
