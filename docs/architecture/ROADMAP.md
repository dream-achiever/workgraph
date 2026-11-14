# Roadmap

Horizon is product intent, not a promise of calendar dates.

> **Sequencing:** See [Decision 017](../decisions/017-mvp-before-daemon.md).
> Sync MVP preceded daemon lifecycle. M4a is done.

```text
Done     M1 → … → M3.4 `workgraph watch` → M4a daemon lifecycle (macOS)
         + cross-repo Phases 0–12 ([CROSS_REPO_ROADMAP](./CROSS_REPO_ROADMAP.md))
         + agent hub (ADR-0042..0045), product plan v1 A0–A7 (ADR-0046..0054)
         + product plan v2 B and C (ADR-0055..0057)
Next     Product plan v3: D (improve what exists), then E (new features)
         — see [product-plan-v3/](./product-plan-v3/README.md)
Later    Linux and Windows parity (deferred in the product plan)
```

Frozen why/what-not: root [`VISION.md`](https://github.com/dream-achiever/workgraph/blob/main/VISION.md) ([Decision 024](../decisions/024-frozen-vision-v1.md)).
How/when for the cross-repo MCP orchestrator: [CROSS_REPO_ROADMAP.md](./CROSS_REPO_ROADMAP.md).
How/when for the agent hub: [PRODUCT_PLAN.md](./PRODUCT_PLAN.md) (versions 1 and 2) and
[product-plan-v3/](./product-plan-v3/README.md) (next).

## Near-term (value first)

| Phase | Outcome |
|-------|---------|
| CodeGraph Plugin | Done — Decision 018 |
| Graphify Plugin | Done — Decision 019 |
| Job handler wiring | Done — Decision 020 |
| `workgraph watch` (MVP) | Done — Decision 021 |
| Daemon lifecycle (M4a) | Done — Decision 022 / ADR-0018 |
| Agent hub (one MCP registry, skills folder, instructions for every AI client) | Done — ADR-0042..0045 |
| Product plan v1 (consent and undo, clients as data, MCP lifecycle, index trust, checkout roles, triggers, data connections) | Done — ADR-0046..0054 |
| Product plan v2 (B: harden; C: new features) | Done — ADR-0055..0057 ([PRODUCT_PLAN.md](./PRODUCT_PLAN.md)) |
| Product plan v3 (D: improve; E: new features) | Next — [product-plan-v3/](./product-plan-v3/README.md) |

## Later

- Stable external plugin API, installers, operability, performance budgets
- Linux and Windows parity (file lock, client paths, service manager, notifications) when cross-platform work is scheduled

## Explicitly out of product scope (unchanged)

| Idea | Why |
|------|-----|
| Cloud multi-tenant control plane | Out of product scope ([VISION.md](https://github.com/dream-achiever/workgraph/blob/main/VISION.md) Principle 1) |
| Replacing CodeGraph / Graphify engines | Plugins orchestrate; engines stay external |
| Embeddings / LLM ranking or inference in workgraph | Permanent non-goal ([VISION.md](https://github.com/dream-achiever/workgraph/blob/main/VISION.md) Principle 4; Decision 024). Plan v3 wires the user's own local model clients and runs commands the user names; it never calls a model itself |
