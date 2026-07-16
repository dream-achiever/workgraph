# ADR-0013: Testing strategy

- **Status:** Proposed
- **Date:** 2026-07-14

## Context

Enterprise quality requires automated proof. Full OS VM matrices on every PR are costly.

## Decision

- Table-driven unit tests for domain/policy
- Fake ports for application tests
- SQLite integration tests in temp dirs
- Fake plugin binary for plugin host tests
- Build-tagged OS adapter tests; CI matrix: ubuntu + macos + windows for portable packages; OS-specific jobs where needed
- Smoke script in releases

**Rule:** No feature merges without tests at the appropriate layer.

## Consequences

**Positive:** Sustainable CI; confidence at seams.

**Negative:** Some service-manager bugs only appear on real OS — mitigate with manual smoke checklist.
