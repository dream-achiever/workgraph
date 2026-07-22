# ADR-0027: Impact intelligence — affected tests and affected services

- **Status:** Accepted; Phase 9a implemented, 9b deferred
- **Date:** 2026-07-22
- **Related:** [ADR-0024](./0024-pluginhost-query-verbs.md),
  [ADR-0020](./0020-cross-repo-scope-and-non-goals.md),
  [CROSS_REPO_ROADMAP.md](../CROSS_REPO_ROADMAP.md) Phase 9,
  `src/workgraph/graph/blast_radius.py`,
  `src/workgraph/graph/affected_tests.py`,
  `src/workgraph/mcp/ranking.py`

## Context

EM item **2** (test suite integration) is **[shipped]** for in-repo
recommendations (Phase 9a). EM item **4** (CI/CD / affected services) remains
**[gap — deferred]**. Closest building blocks:

- `graph/blast_radius.py` + `OP_IMPACT` (in-repo impact via CodeGraph)
- `mcp/ranking.py::hops_from_seed` (cross-repo edge hops)
- `cross_repo_edges` dependency / contract / coupling types

WorkGraph must **recommend** affected tests and services; **execution**
(running tests, triggering deploys) stays owned by CI/CD — permanent
non-goal per ADR-0020 / VISION ("agents that take action").

## Litmus test

Recommending impact from existing graphs + edges is orchestration.
Running pytest or kicking Argo/Jenkins would be reinvention / action — out
of scope.

## Decision

1. **Affected tests:** extend the in-repo impact walk to classify symbols as
   test vs non-test. Prefer CodeGraph node-kind / path fields from
   `query -j` / `impact -j` when present; only then a scoped path/naming
   heuristic. Do not invent a parallel test index.
2. **Affected services:** treat “repos within N hops of this change” via
   `hops_from_seed` (+ existing edge types) as the service recommendation
   basis — repos, not deploy units.
3. **MCP tools:** `workgraph_affected_tests(repo, symbol|commit_range)`,
   `workgraph_affected_services(repo, commit_range)` — both return
   recommendations with `source=cli` / `source=edge_store` provenance
   (ADR-0024).
4. **Non-goals:** executing tests, triggering deploys, environment/deploy
   state (see Decision 027 — EM item ③ still open).

## Litmus (CodeGraph `impact -j`, 2026-07-22)

Observed node shape: `{name, kind, filePath, startLine}` with
`kind ∈ {function, file}` only — **no** dedicated test kind. Classification
therefore checks kind against a forward-compatible test-kind set first, then
falls back to path (`tests/`, `src/test/`, …) and filename / `test_*` name
heuristics in `graph/affected_tests.py`.

## Sequencing

- **9a (shipped):** `workgraph_affected_tests(repo, symbol)` — in-repo only.
  `commit_range` deferred until a provider verb exposes commit-aware impact.
- **9b (deferred with EM ④):** `workgraph_affected_services`.

## Consequences

- Phase 9a builds on blast-radius / `OP_IMPACT` rather than a green-field
  impact engine.
- Exit criteria (9a): symbol with a known in-repo test dependency surfaces
  that test with `source=cli` (`tests/test_affected_tests.py`).
- Cross-repo “affected services” remains Phase 9b / EM ④.
