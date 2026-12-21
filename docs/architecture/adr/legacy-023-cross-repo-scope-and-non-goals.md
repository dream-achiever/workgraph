# Decision 023 — Cross-repo scope and non-goals (Phase 0)

| Field | Value |
|-------|-------|
| Status | Accepted |
| Date | 2026-07-18 |
| Kind | Product scope |
| Canonical ADR | [ADR-0020](0020-cross-repo-scope-and-non-goals.md) |
| Spikes | [Investigation 004](../investigations/investigation-004-graphify-global-merge-quality.md) |

Scaffold Decision **020** is already [job-handler wiring](legacy-020-job-handler-wiring.md).
Phase 0 asked for `docs/decisions/020-cross-repo-scope-and-non-goals.md`; that
filename would collide. This Decision **023** is the scaffold index entry;
full ADR text (pivot, verbatim non-goals table, name candidates, investigation
link) lives in **ADR-0020**.

## Decision (summary)

1. Pivot from “keep CodeGraph/Graphify fresh per repo” to **local-first
   cross-repo coupling** (see `CROSS_REPO_ROADMAP.md`).
2. Non-goals vs. workgraph.ai are fixed in ADR-0020 (table copied verbatim from
   the roadmap).
3. Graphify `merge-graphs` is a namespaced union, not coupling — workgraph owns
   cross-repo edges in later phases.
4. Product name **`workgraph`** selected (ADR-0020 Resolution); selection was
   outside this repo’s decision process.
