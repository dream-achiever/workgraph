# Decision 009 — GitHub Actions CI

## Status

Superseded by [ADR-0090](../architecture/adr/0090-no-paid-services.md) (2026-11-30): workgraph uses nothing that costs money, so there is no hosted CI; run `scripts/check.sh` locally.

## Context

Enterprise quality requires automated proof on every PR.

## Decision

Workflow `.github/workflows/ci.yml`:

- Matrix: Python **3.12** and **3.13** on `ubuntu-latest`
- Steps: `uv sync --frozen`, Ruff, Black, MyPy, Pytest+coverage, MkDocs strict
- Separate job runs pre-commit

## Rationale

- Two modern CPython versions catch incompatibilities early.
- `ubuntu-latest` is enough for M1 (no OS-specific adapters yet). Expand the OS
  matrix when M2 service adapters land.

## Consequences

- Windows/macOS CI cost deferred until there is code that needs it.
