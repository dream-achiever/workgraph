# Milestone 1 — Production repository scaffold

**Status:** Complete
**Formerly mapped as:** Architecture doc “M0 — Skeleton”
**Business logic:** None (by design)

## Why this is “Milestone 1”

The implementation brief asked for a releasable **production-grade repository** with the Python quality toolchain and governance files, and explicitly forbade business logic.

That scope matches the architecture package’s **skeleton** milestone, not the former “daemon core” M1. To avoid two competing numbering schemes:

| This repo’s milestones | Ships |
|------------------------|--------|
| **M1 (this)** | Tooling, package skeleton, CI/CD, docs, governance |
| **M2 (next)** | Daemon core / on-demand sync (former architecture M1) |
| **M3+** | Automation, policy, plugins… (shifted +1 from old M2+) |

See [MILESTONES.md](./MILESTONES.md) for the updated plan.

## Exit criteria

- [x] Installable package via `uv sync`
- [x] Lint/format/typecheck/test wired
- [x] Docs site builds (`mkdocs build`)
- [x] CI, Release Please, Dependabot, pre-commit present
- [x] Apache-2.0 + community/governance files
- [x] Decision docs for every scaffold choice
- [x] No daemon/business logic
