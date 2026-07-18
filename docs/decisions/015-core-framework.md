# Decision 015 — Core framework (M2a) without discovery/hooks

## Status

Accepted

## Context

Maintainers asked for the **core framework** only: DI, configuration, logging,
event bus, plugin manager, platform abstraction, SQLite, scheduler, and worker
pool — explicitly **without** repository discovery or git hooks.

## Decision

Ship these as cohesive packages under `src/workgraph/` in one releasable cut
(**M2a**). Defer discovery, hooks, IPC daemon loop, and first-party tool wrappers
to a later milestone.

## Challenges / constraints

| Ask | Response |
|-----|----------|
| Full DI framework | **Rejected.** Tiny `Container` (register/resolve) — no autowiring magic. |
| Durable outbox | **Deferred.** In-process bus only; outbox when crash-safe side effects need it. |
| Full plugin RPC | **Partial.** Manager + `PluginHost` protocol; stdio JSON-RPC arrives with real plugins. |
| OS service install | **Out of scope.** `platform` covers paths/OS identity/clock, not launchd/systemd. |
| 100% coverage forever | **Relaxed to 90%.** Documented in Decision 016. |

## Consequences

- Modules import each other only through small protocols/`Container` wiring.
- A `build_container()` helper is the composition root for tests and future daemon.
