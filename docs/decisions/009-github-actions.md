# Decision 009 — GitHub Actions CI

## Status

Accepted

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
