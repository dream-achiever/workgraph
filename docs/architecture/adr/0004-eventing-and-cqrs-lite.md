# ADR-0004: Eventing and CQRS-lite

- **Status:** Proposed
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
