# ADR-0001: Core language — Go

- **Status:** Superseded by [ADR-0015](./0015-language-python.md)
- **Date:** 2026-07-14
- **Superseded:** 2026-07-14

## Context

workgraph is a cross-platform background daemon with a CLI, OS service integration, SQLite, worker pool, and out-of-process plugins. Language choice dominates packaging, concurrency model, and contributor pool.

## Decision

~~Implement the daemon and CLI in **Go (1.22+)**, single module.~~

**Superseded:** Python 3.12+ with uv ([ADR-0015](./0015-language-python.md)), per Milestone 1 repository direction.

## Original rationale (retained for history)

Go offered static binaries and a strong cross-compile story. Those benefits remain relevant if Python packaging or service UX becomes a bottleneck — reopen via a new ADR rather than silently reverting.
