# ADR-0027: Impact intelligence — affected tests and affected services

- **Status:** Accepted (design); implementation tracked as Phase 9
- **Date:** 2026-07-22
- **Related:** [ADR-0024](./0024-pluginhost-query-verbs.md),
  [ADR-0020](./0020-cross-repo-scope-and-non-goals.md),
  [CROSS_REPO_ROADMAP.md](../CROSS_REPO_ROADMAP.md) Phase 9,
  `src/workgraph/graph/blast_radius.py`,
  `src/workgraph/mcp/ranking.py`

## Context

EM items **2** (test suite integration) and **4** (CI/CD deployments) are
**[gap — new work]**. Closest **[shipped]** building blocks:

- `graph/blast_radius.py` + `OP_IMPACT` (in-repo impact via CodeGraph)
- `mcp/ranking.py::hops_from_seed` (cross-repo edge hops)
- `cross_repo_edges` dependency / contract / coupling types

WorkGraph must **recommend** affected tests and services; **execution**
(running tests, triggering deploys) stays owned by CI/CD — permanent
non-goal per ADR-0020 / VISION (“agents that take action”).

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

## Consequences

- Phase 9 builds on blast-radius rather than a green-field impact engine.
- Exit criteria: Campaign fixture change with a known in-repo test and a
  known `contract_match` (or config) edge surfaces both the test and the
  coupled repo with provenance tags.
