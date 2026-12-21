# Decision 014 — Milestone 1 boundary (no business logic)

## Status

Superseded by [Decision 015](legacy-015-core-framework.md): Milestone 1 (scaffold only) is closed; later milestones add the daemon and its features.

## Context

Architecture formerly called “daemon core” Milestone 1. The implementation brief
asks for a production repository **without** business logic.

## Decision

**Milestone 1** = scaffold only:

Allowed: packaging, CLI `version`, tests of that surface, docs, CI/CD, governance.

Forbidden: discovery, SQLite jobs, plugins, hooks, watchers, schedulers, service
managers, event bus implementations.

## Rationale

- Releasable empty products beat unfinished daemons on `main`.
- Forces quality gates to exist before complexity hides incomplete tooling.

## Consequences

- Former architecture M1 becomes **implementation M2** ([MILESTONES.md](../MILESTONES.md)).
- PRs that sneak daemon code into M1 should be rejected or retargeted.
