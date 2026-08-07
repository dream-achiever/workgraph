# ADR-0005: Jobs, workers, and scheduler

- **Status:** Accepted
- **Date:** 2026-07-14

## Context

Sync work must be durable, retryable, coalesced, and limited so laptops remain usable.

## Decision

- Persist jobs in SQLite (`pending|running|succeeded|failed|cancelled`)
- Worker pool claims via atomic status transitions
- Coalesce key: `(repo_id, plugin_id, job_kind)`
- Scheduler writes `SyncRequested`-derived jobs; does not execute tools itself
- Retry with exponential backoff + max attempts; poison queue visible in `jobs`

## Consequences

**Positive:** Inspectable; restart-safe; simple.

**Negative:** Not a general workflow engine (by design).

**Rejected:** Temporal/Cadence, Redis+Asynq (extra daemon dependency), OS cron alone (no coalesce/IPC).
