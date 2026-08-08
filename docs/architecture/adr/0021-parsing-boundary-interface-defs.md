# ADR-0021: Parsing boundary — interface defs vs language parsing

- **Status:** Accepted
- **Date:** 2026-07-18
- **Related:** [VISION.md](https://github.com/dream-achiever/workgraph/blob/main/VISION.md),
  [CROSS_REPO_ROADMAP.md](../CROSS_REPO_ROADMAP.md) Phase 3,
  [ADR-0020](./0020-cross-repo-scope-and-non-goals.md)

## Context

VISION.md’s responsibility split lists **“Language parsing”** under what
workgraph does **not** own (providers do). Phase 3 of the cross-repo roadmap
needs to parse OpenAPI / protobuf / GraphQL interface-definition files to
extract route and RPC signatures for `contract_match` correlation.

That raised a Phase 0 question: would Phase 3 violate the vision by “doing
language parsing” inside workgraph?

## Decision

**Accepted:** Reading a narrow declarative interface-definition file for
signatures is **not** “language parsing” under VISION.md.

| Term | Meaning here | Owner |
|------|----------------|-------|
| **Language parsing** | Parsing general-purpose source (Python / Java / Go / …) into symbols, calls, and ASTs | CodeGraph / Graphify (providers) |
| **Interface-definition / manifest parsing** | Reading a constrained declarative file for coordinates or route/RPC signatures (`package.json`, `pyproject.toml`, `pom.xml`, OpenAPI, `.proto`, GraphQL SDL) | workgraph correlators (Phases 2–3) |

Phase 2 already depends on manifest parsing; that was never in question.
Phase 3 OpenAPI/proto/GraphQL parsing is the **same category**: extract
structured signatures for correlation, then match them to outbound call sites
already present in provider graphs (reuse CodeGraph call-graph edges — do not
re-parse application source).

## Consequences

- Phase 3 may ship OpenAPI/proto/GraphQL readers without a vision amendment.
- workgraph still must not grow a general-purpose language parser or replace
  CodeGraph/Graphify for symbol indexing.
- Call-site discovery stays on provider edges; workgraph correlates, it does
  not re-implement language analysis.
