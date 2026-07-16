# Decision 004 — Ruff and Black

## Status

Accepted (with challenge)

## Context

The brief requires **both** Ruff and Black. Ruff also ships a formatter that is
largely Black-compatible. Running two formatters is usually unnecessary.

## Challenge

Prefer a single formatter to reduce CI time and config drift. Ruff format would
suffice alone for lint+format.

## Decision

For Milestone 1 we honor the brief literally:

| Tool | Role |
|------|------|
| **Ruff** | Lint only (`ruff check`), including import sorting |
| **Black** | Canonical formatter |

`ruff format` is **not** enabled in pre-commit or CI so the two tools cannot fight.

Line length **88** (Black default) is shared in both configs.

## Revisit

After M1, a follow-up ADR may drop Black and switch to `ruff format` if maintainers
agree. Do not enable both formatters simultaneously.
