# Decision 027 — EM item ③ “Service on Non-Prod” remains open

| Field | Value |
|-------|-------|
| Status | Open — needs EM input |
| Date | 2026-07-22 |
| Kind | Product clarification (no phase scoped) |
| Related | [ADR-0020](../architecture/adr/0020-cross-repo-scope-and-non-goals.md), [VISION.md](../../VISION.md), [docs/BUILT.md](../BUILT.md), [ADR-0027](../architecture/adr/0027-impact-intelligence-affected-tests-services.md) |

## Context

EM whiteboard item **③ “Service on Non-Prod”** could not be disambiguated
from the whiteboard image or ChatGPT transcripts. Nothing in the codebase
(including BUILT’s “not built yet” table) references environment or
deployment state. This is **[open — needs EM input]** — not a gap in an
existing design.

## Candidate readings (do not choose yet)

- **(a) Deployment-state awareness** — which branch/commit of a service is
  *actually running* in a non-prod environment right now, so AI context can
  reflect deployed reality rather than only the developer’s local checkout.
- **(b) Environment-topology awareness** — per-environment
  config/endpoints/flags for a service, independent of any particular
  commit.

Either reading may conflict with ADR-0020 / VISION (no ticket/chat/incident
connectors; no agents that take action; local-first / offline). A future ADR
must reconcile the chosen reading with those invariants before any phase is
scoped.

## Decision

Record the item as **explicitly open**. Do **not** append a CROSS_REPO phase
for it. Bring (a) vs (b) back to the EM as a direct question.

## Consequences

- Traceability tables list item ③ as open pending EM clarification.
- Phase 9 “affected services” means **repo hop recommendations**, not
  deploy/environment state (ADR-0027).
