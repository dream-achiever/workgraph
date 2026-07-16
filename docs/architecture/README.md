# DevGraph Architecture

**Status:** Milestone 1 scaffold implemented; design package remains the system blueprint
**Audience:** Maintainers, contributors, and future plugin authors
**Last updated:** 2026-07-14

DevGraph is a production-grade, cross-platform developer infrastructure daemon that automatically discovers repositories and keeps managed developer tools (CodeGraph, Graphify, and future plugins) synchronized — *install once, forget forever*.

**Language:** Python 3.12+ ([ADR-0015](./adr/0015-language-python.md)).
**Current code:** Milestone 1 scaffold only — [MILESTONE_1.md](./MILESTONE_1.md).

## Documents

| # | Deliverable | Location |
|---|-------------|----------|
| 1 | Overall architecture | [ARCHITECTURE.md](./ARCHITECTURE.md) |
| 2 | Component diagram | [diagrams/components.md](./diagrams/components.md) |
| 3 | Package diagram | [diagrams/packages.md](./diagrams/packages.md) |
| 4 | Sequence diagrams | [diagrams/sequences.md](./diagrams/sequences.md) |
| 5 | Repository layout | [LAYOUT.md](./LAYOUT.md) |
| 6 | Architecture Decision Records | [adr/README.md](./adr/README.md) |
| 7 | Roadmap | [ROADMAP.md](./ROADMAP.md) |
| 8 | Milestones | [MILESTONES.md](./MILESTONES.md) |
| 9 | Risk analysis | [RISKS.md](./RISKS.md) |
| 10 | Technology decisions | [TECH.md](./TECH.md) (+ ADRs) |

Supporting:

- [REQUIREMENTS_CHALLENGE.md](./REQUIREMENTS_CHALLENGE.md) — principled pushback on the brief
- [GLOSSARY.md](./GLOSSARY.md)

## Approval gate

Milestone 1 scaffold is implemented. Further milestones still require explicit go-ahead for scope.

Agreeing to this package means agreeing to:

1. Scope and non-goals in `ARCHITECTURE.md`
2. Language and plugin model (`ADR-0015`, `ADR-0002`)
3. Milestone slicing in `MILESTONES.md` (M1 = scaffold; M2 = daemon core)
4. Acceptance of challenged items in `REQUIREMENTS_CHALLENGE.md`
5. Scaffold decisions in [`../decisions/`](../decisions/index.md)
