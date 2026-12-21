# workgraph Architecture

**Status:** M4a shipped (v0.8.0); cross-repo Phases **0–12** shipped
([CROSS_REPO_ROADMAP.md](./CROSS_REPO_ROADMAP.md)); agent hub and product
plans v1 and v2 shipped ([PRODUCT_PLAN.md](./PRODUCT_PLAN.md)), v3 planned
([product-plan-v3/](./product-plan-v3/README.md));
living snapshot [BUILT.md](../BUILT.md). Frozen vision:
[`VISION.md`](https://github.com/dream-achiever/workgraph/blob/main/VISION.md) ([Decision 024](adr/legacy-024-frozen-vision-v1.md)).
**Audience:** Maintainers, contributors, and future plugin authors
**Last updated:** 2026-11-14

workgraph is a local-first **workspace intelligence orchestrator**: a
cross-platform daemon that discovers repositories and keeps provider tools
(CodeGraph, Graphify) synchronized, plus a single offline MCP entry point for
cross-repository context — *install once, forget forever*. It does not replace
those providers and does not use embeddings or LLMs in its own code.

**Language:** Python 3.12+ ([ADR-0015](./adr/0015-language-python.md)).
**Shipped code:** M1–M4a and cross-repo Phases 0–7 / 9 — see
[MILESTONES.md](./MILESTONES.md) and [BUILT.md](../BUILT.md).

## Documents

| # | Deliverable | Location |
|---|-------------|----------|
| — | Frozen vision (why / what-not) | [`VISION.md`](https://github.com/dream-achiever/workgraph/blob/main/VISION.md) |
| — | Cross-repo / MCP how-and-when | [CROSS_REPO_ROADMAP.md](./CROSS_REPO_ROADMAP.md) |
| 1 | Overall architecture | [ARCHITECTURE.md](./ARCHITECTURE.md) |
| 2 | Component diagram | [diagrams/components.md](./diagrams/components.md) |
| 3 | Package diagram | [diagrams/packages.md](./diagrams/packages.md) |
| 4 | Sequence diagrams | [diagrams/sequences.md](./diagrams/sequences.md) |
| 5 | Repository layout | [LAYOUT.md](./LAYOUT.md) |
| 6 | Architecture Decision Records | [adr/README.md](./adr/README.md) |
| 7 | Roadmap | [ROADMAP.md](./ROADMAP.md) |
| 7a | Product plan v1 and v2 (agent hub and beyond) | [PRODUCT_PLAN.md](./PRODUCT_PLAN.md) |
| 7b | Product plan v3 (planned) | [product-plan-v3/README.md](./product-plan-v3/README.md) |
| 8 | Milestones | [MILESTONES.md](./MILESTONES.md) |
| 9 | Risk analysis | [RISKS.md](./RISKS.md) |
| 10 | Technology decisions | [TECH.md](./TECH.md) (+ ADRs) |

Supporting:

- [WORKTREE.md](./WORKTREE.md) — linked-worktree implementation + diagrams (porting guide for Campaign AI DLC)
- [REQUIREMENTS_CHALLENGE.md](./REQUIREMENTS_CHALLENGE.md) — principled pushback on the brief
- [GLOSSARY.md](./GLOSSARY.md)

## Approval gate

Milestone 1 scaffold is implemented. Further milestones still require explicit go-ahead for scope.

Agreeing to this package means agreeing to:

1. Scope and non-goals in `ARCHITECTURE.md`
2. Language and plugin model (`ADR-0015`, `ADR-0002`)
3. Milestone slicing in `MILESTONES.md` (M1 = scaffold; M2 = daemon core)
4. Acceptance of challenged items in `REQUIREMENTS_CHALLENGE.md`
5. Scaffold decisions in [legacy decisions](adr/README.md#legacy-decisions-001-026)
