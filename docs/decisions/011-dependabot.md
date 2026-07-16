# Decision 011 — Dependabot

## Status

Accepted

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
