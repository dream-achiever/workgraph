# Decision 021 — ``workgraph watch`` MVP (M3.4)

| Field | Value |
|-------|-------|
| Status | Accepted |
| Date | 2026-07-15 |
| Kind | Implementation |

## Context

After job wiring (Decision 020), pieces existed in `build_container` but nothing
composed them into a long-running process. `rescan_seconds` was scheduled by
`DiscoveryService.start` yet only exercised when something called
`DiscoveryService.poll`.

## Decision

1. **`WatchApp`** (`src/workgraph/watch.py`) owns the loop: `discovery.poll()` +
   `WorkerPool.poll_once()`. Built via `build_watch_app` → `build_container`;
   CLI stays thin.
2. **`workgraph watch`** with `--config`, `--once`, `--log-level`.
3. **Logging** at INFO: startup summary, git changes, job schedule/dispatch,
   plugin finished/skipped (Event Bus mirror). DEBUG for plugin started.
4. **Shutdown:** SIGINT/SIGTERM → stop watches, `pool.shutdown(wait=True)` so
   in-flight plugin runs finish (SHA only recorded after `ok=True`), close DB.
5. **`--once`:** reconcile + immediate `repo.sync` for each repo + drain
   workers — smoke without holding a terminal.
6. **Discover ⇒ sync:** newly discovered (or relocated) repos enqueue
   `repo.sync` immediately so a cold start indexes without waiting for a
   later git event.
7. **Two instances:** documented as unsafe for M3.4; single-instance lock
   delivered in M4a ([Decision 022](legacy-022-daemon-lifecycle.md) / ADR-0018).

## Consequences

Manual validation against real repos preceded M4a/M4b.
