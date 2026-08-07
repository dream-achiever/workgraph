# ADR-0003: SQLite as orchestration store

- **Status:** Accepted
- **Date:** 2026-07-14

## Context

The daemon needs durable state for repos, jobs, schedules, hook inventory, and idempotency — local, zero-ops, embeddable.

## Decision

Use **SQLite** (WAL mode) as the only orchestration database. Schema evolved via numbered SQL migrations embedded in the binary.

Store **orchestration data only**. Never store CodeGraph symbols or Graphify graphs.

## Consequences

**Positive:** Zero ops; ACID; excellent Go tooling; easy support bundles (copy one file).

**Negative:** Single-writer pressure; must keep transactions short; not a distributed store (acceptable).

**Rejected:** JSON files (concurrency/corruption), Postgres-on-laptop (ops), Bolt/bbolt (querying jobs less ergonomic).
