# Decision 006 — Pytest and coverage

## Status

Accepted

## Context

Every feature needs tests. Milestone 1 has almost no behavior — still needs
proof that packaging and the version CLI work.

## Decision

- **Pytest** is the test runner.
- Coverage is collected on the `workgraph` package with **`fail_under = 100`**
  while the package remains tiny.

## Rationale

- 100% is achievable and keeps dead code out of a scaffold.
- When daemon modules arrive (M2), reconsider the gate (e.g. 90%) rather than
  diluting tests — track via a new decision if lowered.

## Consequences

- Every new module needs tests in the same PR.
- Untestable defensive branches must be exercised with mocks (see version fallback test).
