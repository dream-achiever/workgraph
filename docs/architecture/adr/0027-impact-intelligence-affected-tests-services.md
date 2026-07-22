# ADR-0027: In-repo affected-test recommendations

- **Status:** Accepted; implemented (Phase 9)
- **Date:** 2026-07-22
- **Related:** [ADR-0024](./0024-pluginhost-query-verbs.md),
  [ADR-0020](./0020-cross-repo-scope-and-non-goals.md),
  [CROSS_REPO_ROADMAP.md](../CROSS_REPO_ROADMAP.md) Phase 9,
  `src/workgraph/graph/blast_radius.py`,
  `src/workgraph/graph/affected_tests.py`

## Context

EM item **2** (test suite integration) needed a recommendation surface on top
of shipped `OP_IMPACT` / blast-radius. WorkGraph **recommends** affected
tests; **execution** stays with CI (ADR-0020 / VISION — agents that take
action are a permanent non-goal).

## Litmus test

Recommending impact from existing graphs is orchestration. Running pytest is
not.

## Decision

1. MCP tool `workgraph_affected_tests(repo, symbol)` — in-repo only.
2. Classify CodeGraph `impact -j` nodes as tests: prefer a test-like `kind`
   when present; otherwise path/name heuristics
   (`graph/affected_tests.py`). Litmus (2026-07-22): CodeGraph exposes
   `kind ∈ {function, file}` only — no dedicated test kind.
3. Provenance: `source=cli` (ADR-0024).
4. Non-goals: executing tests; inventing a parallel test index; ticket/deploy
   connectors (ADR-0020).

## Consequences

- Phase 9 exit criteria: a symbol with a known in-repo test dependency
  surfaces that test with `source=cli` (`tests/test_affected_tests.py`).
