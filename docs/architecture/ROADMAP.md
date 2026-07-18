# Roadmap

Horizon is product intent, not a promise of calendar dates.

> **Sequencing:** See [Decision 017](../decisions/017-mvp-before-daemon.md).
> Sync MVP preceded daemon lifecycle. M4a is done; M4b (hooks) remains deferred.

```text
Done     M1 → … → M3.4 `workgraph watch` → M4a daemon lifecycle (macOS)
Next     Manual soak of LaunchAgent; cross-repo track ([CROSS_REPO_ROADMAP](./CROSS_REPO_ROADMAP.md)); M4b optional
Later    Harden / ecosystem · Windows service parity
```

Frozen why/what-not: root [`VISION.md`](../../VISION.md) ([Decision 024](../decisions/024-frozen-vision-v1.md)).
How/when for the cross-repo MCP orchestrator: [CROSS_REPO_ROADMAP.md](./CROSS_REPO_ROADMAP.md).

## Near-term (value first)

| Phase | Outcome |
|-------|---------|
| CodeGraph Plugin | Done — Decision 018 |
| Graphify Plugin | Done — Decision 019 |
| Job handler wiring | Done — Decision 020 |
| `workgraph watch` (MVP) | Done — Decision 021 |
| Daemon lifecycle (M4a) | Done — Decision 022 / ADR-0018 |

## Deferred (not cancelled)

| ID | Scope | Why later |
|----|-------|-----------|
| M4b | Optional hook debounce ping | Best-effort; must not gate correctness (ADR-0017) |

## Later

- Stable external plugin API, installers, operability, performance budgets
- Windows parity (fingerprint / service) when cross-platform work is scheduled

## Explicitly out of product scope (unchanged)

| Idea | Why |
|------|-----|
| Cloud multi-tenant control plane | Out of product scope ([VISION.md](../../VISION.md) Principle 1) |
| Replacing CodeGraph / Graphify engines | Plugins orchestrate; engines stay external |
| Embeddings / LLM ranking or inference in workgraph | Permanent non-goal ([VISION.md](../../VISION.md) Principle 4; Decision 024) |
