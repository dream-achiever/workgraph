# Decision 002 — `src/` layout

## Status

Accepted

## Context

Python projects can place packages at the repository root or under `src/`.

## Decision

Use the **`src/workgraph`** layout with Hatchling as the build backend.

## Rationale

- Prevents accidentally importing the working tree instead of the installed package.
- Matches modern packaging guidance and plays well with editable installs via uv.
- Keeps tests, docs, and packaging metadata clearly separated from importable code.

## Consequences

- `mypy_path` / pytest must resolve the installed or `src` path (configured in `pyproject.toml`).
- Future packages (e.g. plugins) can live as additional dirs under `src/` or as extras — decide in M2+.
