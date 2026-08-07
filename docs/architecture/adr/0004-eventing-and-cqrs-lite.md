# ADR-0004: Eventing and CQRS-lite

- **Status:** Accepted (amended 2026-08-07)
- **Date:** 2026-07-14

## Context

Brief requires event-driven design and CQRS. Over-interpretation leads to event sourcing and external brokers unsuitable for a personal daemon.

## Decision

1. **In-process event bus** for fan-out between components.
2. **Optional durable outbox** table for events that must survive crash before side effects complete.
3. **CQRS-lite:** separate command and query handlers; shared SQLite; no event-sourced aggregates; no separate read database.

## Consequences

**Positive:** Testable flows; clear write vs read paths; enough audit via job history.

**Negative:** No time-travel replay of domain events (use job logs instead).

**Rejected:** Kafka/NATS, full event sourcing, saga frameworks.

## Amendment (2026-08-07) — points 1–2 shipped, point 3 not pursued

Point 1 (in-process event bus): shipped, cites this ADR in its own
docstring. Point 2 (optional durable outbox): correctly never built — the
original decision marked it optional, and nothing since has needed it.
Point 3 (CQRS-lite: separate command and query handler classes): no
structural equivalent exists anywhere in the codebase — read and write
operations are handled by direct function/method calls, not a formal
Command/QueryHandler split, through every phase shipped to date.

**Status: Accepted (amended 2026-08-07)** — points 1–2 stand as decided;
point 3 is retired as not pursued, not as still-pending.
