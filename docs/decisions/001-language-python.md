# Decision 001 — Language: Python 3.12+

## Status

Accepted (Milestone 1)

## Context

Architecture ADR-0001 proposed Go. The Milestone 1 implementation brief requires
`pyproject.toml`, uv, Ruff, Black, MyPy, Pytest, and MkDocs — a Python toolchain.

## Decision

workgraph is implemented in **Python 3.12+**. See
[ADR-0015](../architecture/adr/0015-language-python.md).

## Consequences

- Packaging and docs share one language with Graphify.
- Single-binary OS service story is deferred (acceptable for M1–M2).
- Type safety relies on MyPy + discipline, not the compiler.
