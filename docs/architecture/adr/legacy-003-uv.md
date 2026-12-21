# Decision 003 — uv as package manager

## Status

Accepted

## Context

pip+venv, Poetry, PDM, and uv all manage Python environments. The brief requires **uv**.

## Decision

- **uv** is the only supported installer for contributors and CI.
- Lockfile: `uv.lock` (committed).
- Dev tools live in the `dev` dependency group (`[dependency-groups]`).

## Rationale

- Fast, deterministic resolves; first-class lockfile; excellent CI caching (`astral-sh/setup-uv`).
- Avoids maintaining parallel Poetry/`requirements.txt` stories.

## Consequences

- Docs and CI mention `uv sync` / `uv run` exclusively.
- Dependabot uses the `uv` ecosystem.
