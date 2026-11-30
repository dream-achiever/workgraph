# Decision 011 — Dependabot

## Status

Superseded by [ADR-0090](../architecture/adr/0090-no-paid-services.md) (2026-11-30): workgraph uses nothing that costs money, so there is no hosted CI; run `scripts/check.sh` locally.

## Context

Dependency drift is a security and bit-rot risk.

## Decision

Enable Dependabot for:

- **`uv`** ecosystem (Python deps / lockfile)
- **`github-actions`** ecosystem

Weekly schedule, labeled `dependencies`.

## Rationale

- Matches the brief; pairs with uv lockfiles.
- Human review still required — bots propose, maintainers accept.

## Consequences

- Expect regular small PRs; batch when noisy.
