# ADR-0016: Manual DI container

- **Status:** Accepted
- **Date:** 2026-07-14

## Context

We need Dependency Injection for testability without adopting a heavyweight DI
framework.

## Decision

Provide `workgraph.di.Container`: explicit `register` / `resolve` with optional
singleton factories. Composition lives in `workgraph.framework.build_container`.

## Consequences

**Positive:** Obvious wiring; easy fakes in tests; no import-time magic.

**Negative:** No decorator-based injection; callers must resolve at edges.

**Rejected:** `dependency-injector`, `punq` as hard requirements, service locator globals.
