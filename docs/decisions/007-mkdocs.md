# Decision 007 — MkDocs Material

## Status

Accepted

## Context

The brief requires MkDocs. Architecture docs already live under `docs/`.

## Decision

Use **MkDocs** with the **Material** theme, `mkdocs build --strict` in CI.

## Rationale

- Material is the de facto professional default for Python OSS docs.
- Strict mode fails on broken links — keeps decision/architecture trees honest.
- Architecture markdown stays in-tree and is linked from the nav (single source).

## Consequences

- Root governance files (`CONTRIBUTING.md`, etc.) remain at repo root for GitHub
  UX; docs site pages link out or summarize.
