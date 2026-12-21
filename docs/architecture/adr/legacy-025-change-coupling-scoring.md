# Decision 025 — Change-coupling scoring (Phase 4)

| Field | Value |
|-------|-------|
| Status | Accepted |
| Date | 2026-07-19 |
| Kind | Implementation |
| Related | [VISION.md](https://github.com/dream-achiever/workgraph/blob/main/VISION.md) (frozen, Decision 024), [CROSS_REPO_ROADMAP.md](../CROSS_REPO_ROADMAP.md) Phase 4, [Investigation 004](../investigations/investigation-004-graphify-global-merge-quality.md) §§B.1–B.4 / B.6–B.9 |

## Context

Phase 4 needs a **coupling-strength** for `edge_type='change_coupling'`.
Repos do not share commits (separate git histories), so “same commit”
metrics do not apply. The score must be:

- **Fully offline** — `git log` only (VISION Principles 1–2); no PR/ticket APIs
- **Deterministic** — same histories → same edges (Principles 4–5)
- **Explainable** — evidence cites real SHAs/timestamps (Principle 7)

Investigation 004 §B.8 predicted *likely* co-change among Campaign siblings
but did not measure it. This decision fixes the formula against those fixtures
before wiring the correlator.

### Fixture probe (2026-07-19, committer dates)

| Pair | 180d commits | Covered within 24h (A/B) | Harmonic rate |
|------|--------------|---------------------------|---------------|
| campaign-dps ↔ binder | 149 / 53 | 49 / 44 | ~0.47 |
| campaign-dps ↔ campaign-admin-be | 149 / 440 | 127 / 268 | ~0.71 |
| binder ↔ campaign-admin-be | 53 / 440 | 50 / 126 | ~0.44 |
| workgraph ↔ campaign-dps (neg) | 18 / 149 | 0 / 0 | 0.00 |

“Covered” = number of commits in that repo that have **at least one**
commit in the other repo within ±24h (unix committer time).

## Decision

### 1. Lookback window: **180 days** (default)

- **90d** already shows sibling co-activity, but binder is sparse (24 commits
  in 90d vs 53 in 180d); 180d keeps binder↔* rates stable.
- **365d** adds volume without changing the negative control (still 0) and
  slows mining; not needed for the Campaign positive control.
- CLI may override with `--window <Nd>` (e.g. `90d`); default remains 180d.
- Rationale is fixture-driven, not an unstated convention.

### 2. Co-change proximity: **24 hours** (`τ = 86400` seconds)

Commits in different repos “couple” when `|t_a − t_b| ≤ τ` using
**committer** unix time from `git log` (`%ct`). This is timezone-stable
(unlike calendar-day bucketing alone) and matches “same working day”
release-train intuition from §B.8.

### 3. Strength formula

For repos `A`, `B` (lexicographic edge direction, same as Phase 2 pairs):

```
covered_A = |{ c ∈ commits(A) : ∃ d ∈ commits(B), |t_c − t_d| ≤ τ }|
covered_B = |{ d ∈ commits(B) : ∃ c ∈ commits(A), |t_c − t_d| ≤ τ }|
rate_A = covered_A / max(|commits(A)|, 1)
rate_B = covered_B / max(|commits(B)|, 1)
confidence = 0                          if rate_A == 0 or rate_B == 0
           = 2 · rate_A · rate_B / (rate_A + rate_B)   otherwise
             (harmonic mean)
```

Emit an edge only when `covered_A ≥ 3` **and** `covered_B ≥ 3` (filters
one-off coincidences).

### 4. Why not raw pair-count / min(n_A, n_B)?

On Campaign data that ratio saturates at 1.0 for almost every sibling pair
(many-to-one matches within 24h). Harmonic mean of **coverage rates** stays
graded (binder↔dps ≈ 0.47 vs dps↔admin ≈ 0.71) and remains explainable as
“fraction of each side’s commits that co-occurred.”

### 5. Evidence (Principle 7)

Each edge’s `evidence` JSON includes: lookback days, `τ`, commit counts,
covered counts, rates, confidence, and up to **10** closest SHA pairs with
ISO timestamps and `|Δt|` seconds — enough to answer “why does this exist?”

`src_ref` / `dst_ref` carry compact rate summaries
(`git:180d;covered=49/149;rate=0.329`).

## Consequences

- Negative control (workgraph ↔ campaign-dps) stays empty under this formula.
- Positive control emits non-empty `change_coupling` among Campaign siblings.
- Phase 4 can surface couplings Phases 2–3 miss (e.g. different ecosystems
  that still co-land on the release train) because the score does not require
  shared manifests or OpenAPI.
- No PR/issue metadata; no LLM; mining is `git log` via subprocess (same
  convention as `gitdiff/`).
