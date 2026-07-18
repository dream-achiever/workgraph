# Decision 013 — Governance files

## Status

Accepted

## Context

Open-source projects need license and community norms to be adoptable and safe.

## Decision

| File | Purpose |
|------|---------|
| `LICENSE` | Apache License 2.0 (full text) |
| `SECURITY.md` | Private vulnerability reporting |
| `CONTRIBUTING.md` | Dev setup and PR norms |
| `CODE_OF_CONDUCT.md` | Contributor Covenant 2.1 |
| `CHANGELOG.md` | Keep a Changelog + Release Please |

Aligned with [ADR-0014](../architecture/adr/0014-open-source-license.md) (Apache-2.0).

## Consequences

- Copyright line uses “workgraph Contributors” until a legal entity is designated.
- SECURITY.md must be updated if private contact email differs from CODEOWNERS.
