# Requirements Challenge

This document records principled disagreements with, and refinements of, the original brief. Approval of the architecture package includes accepting or explicitly overruling these positions.

## C1. “Clean + Hexagonal + SOLID + CQRS + Repository” as equal first-class goals

**Challenge:** Stacking every pattern produces packages that mirror buzzwords, not seams that age well.

**Decision:** Use **hexagonal ports/adapters** as the single structural model; express SOLID as coding standards; use **CQRS-lite** (command/query split at the application boundary only); use repositories for domain aggregates.

**Ask:** Confirm we will reject PRs that add “interface adapters / presenters / enterprise bus” layers without a measured need.

## C2. Full CQRS / Event Sourcing

**Challenge:** Event-sourcing a laptop job queue is over-engineering. Replay is rarely needed; SQLite job history already answers audits.

**Decision:** Durable **job records + optional outbox**; ephemeral in-process bus. No event store, no projections framework.

## C3. “Enterprise quality” vs “enterprise topology”

**Challenge:** Enterprise quality means reliability, clear APIs, tests, semver, security defaults — not Kafka, mesh sidecars, or multi-region HA for a per-user daemon.

**Decision:** Quality bar = correctness under crash/sleep/resume, isolated plugins, documented ops, CI on three OSes. Topology stays local-process.

## C4. In-process plugin loading

**Challenge:** Graphify is Python; CodeGraph may ship its own runtime. Loading foreign runtimes in-process couples lifetimes and crash domains.

**Decision:** **Out-of-process plugins** from day one ([ADR-0002](./adr/0002-plugin-model.md)). Built-in “shim plugins” are still separate processes wrapping CLIs.

## C5. Cross-platform parity in Milestone 1

**Challenge:** Equal polish for Windows SCM + launchd + systemd in M1 slows the first releasable daemon.

**Proposal:** M1 = macOS + Linux user services + foreground mode on all three; M2 = Windows Service adapter to “supported.” Foreground `workgraph daemon` works everywhere from M1 for CI and developers who avoid services.

**Ask:** Approve OS parity schedule in [MILESTONES.md](./MILESTONES.md).

## C6. Distributed event bus

**Challenge:** External brokers add ops burden with no multi-node consumer.

**Decision:** In-process bus only. If a future multi-agent fleet appears, open a new ADR.

## C7. Worker pool frameworks

**Challenge:** Importing heavy workflow engines violates “avoid unnecessary abstractions.”

**Decision:** Small SQLite-backed queue + goroutine pool. Revisit only if fairness/retry semantics outgrow ~500 LOC.

## C8. Scope of “future developer tooling”

**Challenge:** Unbounded scope invites a platform that does nothing well.

**Decision:** v1 plugin contract covers **repo-scoped index/sync tools** only. Formatters, test runners, and deploy tools are explicitly out unless a later ADR expands capability classes.

## C9. Monorepo package sprawl

**Challenge:** One Go package per pattern noun (`/domain/entities`, `/usecases/interactors`, …) harms cohesion.

**Decision:** Package by **capability** (`discovery`, `jobs`, `hooks`, `service`, `plugin`) with `internal/domain` for shared types. See [LAYOUT.md](./LAYOUT.md).

## C10. Documentation vs implementation

**Challenge:** Architecture docs that diverge from code become lies.

**Decision:** ADRs are immutable except supersession; layout/architecture update in the same PR as structural code changes. Milestone exit checklist includes doc sync.
